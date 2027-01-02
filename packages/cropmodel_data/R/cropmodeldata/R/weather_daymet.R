# File: weather_daymet.R
# Daymet V4 daily weather for North America, one request per point. Mirrors
# weather_daymet.py. A point that fails is logged with the reason and the run goes on.
process_weather_daymet <- function(shapefile, start_year, end_year, output_dir, 
                                   id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_daymet")
  current_year <- as.integer(format(Sys.Date(), "%Y"))
  if (end_year >= current_year) {
    message(sprintf("WARNING: Daymet data is not available for the current year (%d). Adjusting end year to %d.",
                    current_year, current_year - 1L))
    end_year <- current_year - 1L
  }
  message(sprintf("--- Starting DAYMET Download (Years: %d-%d) ---", start_year, end_year))
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir,
                            sprintf("%d-01-01", start_year), sprintf("%d-12-31", end_year))
  write_point <- function(point) {
    outcome <- tryCatch({
      .daymet_write_point(point$id, point$lat, point$lon, start_year, end_year, output_dir)
      list(status = "success", reason = "")
    }, error = function(e) {
      .log_point_failure(log_file, point$id, point$lat, point$lon, e)
      outside <- grepl("outside.*coverage", conditionMessage(e), ignore.case = TRUE)
      list(status = if (outside) "outside_coverage" else classify_provider_error(e), reason = conditionMessage(e))
    })
    c(list(point_id = point$id), outcome)
  }
  jobs <- lapply(seq_len(nrow(points)), function(k) as.list(points[k, ]))
  for (outcome in .provider_map(jobs, write_point, n_cores))
    do.call(record_provider_outcome, c(list(output_dir = output_dir), outcome))
  message(sprintf("\nDaymet processing complete. Check the '%s' directory.\n", output_dir))
}

.daymet_write_point <- function(point_id, latitude, longitude, start_year, end_year, output_dir) {
  weather_data <- .daymet_download_range(latitude, longitude, start_year, end_year)
  # Daymet is published by year. For a year it does not have yet, the server returns its
  # whole record instead.
  newest <- max(weather_data$year)
  if (newest < end_year && end_year >= as.integer(format(Sys.Date(), "%Y")) - 1L) {
    if (newest < start_year) stop("Daymet has not published ", start_year, " yet")
    message(sprintf("NOTICE: Daymet is published up to %d; the file for point %s ends there.", newest, point_id))
    end_year <- newest
  }
  weather_data <- weather_data[weather_data$year >= start_year & weather_data$year <= end_year, ]

  # Calculate TAV and AMP
  weather_data$t_avg <- (weather_data$`tmax..deg.c.` + weather_data$`tmin..deg.c.`) / 2
  weather_data$month <- lubridate::month(as.Date(weather_data$yday - 1, origin = paste0(weather_data$year, "-01-01")))
  ta <- .wth_tav_amp(weather_data$year, weather_data$month, weather_data$t_avg)
  tav <- ta[["tav"]]; amp <- ta[["amp"]]

  # Calculate other weather variables
  weather_data$srad_mj <- (weather_data$`srad..W.m.2.` * weather_data$`dayl..s.`) / 1000000
  vp_Pa <- weather_data$`vp..Pa.`
  weather_data$t_dew <- (243.5 * log(vp_Pa / 611.2)) / (17.67 - log(vp_Pa / 611.2))
  es_Pa <- 611.2 * exp((17.67 * weather_data$t_avg) / (weather_data$t_avg + 243.5))
  weather_data$rh_2m <- pmin(100 * (vp_Pa / es_Pa), 100)
  weather_data$wind <- -99
  weather_data$DATE <- sprintf("%d%03d", weather_data$year, weather_data$yday)

  # Daymet uses a 365-day year; repeat day 365 as day 366 in leap years.
  leap_day <- weather_data[lubridate::leap_year(weather_data$year) & weather_data$yday == 365, ]
  if (nrow(leap_day)) {
    leap_day$yday <- 366
    leap_day$DATE <- sprintf("%d366", leap_day$year)
    weather_data <- rbind(weather_data, leap_day)
  }
  weather_data <- weather_data[order(weather_data$year, weather_data$yday), ]
  miss_srad <- is.na(weather_data$srad_mj)
  if (any(miss_srad)) {
    bc_srad <- estimate_srad_bristow_campbell(weather_data$DATE, weather_data$`tmax..deg.c.`,
                                              weather_data$`tmin..deg.c.`, latitude)
    weather_data$srad_mj[miss_srad] <- bc_srad[miss_srad]
  }

  check <- data.frame(DATE = weather_data$DATE, TMAX = weather_data$`tmax..deg.c.`, TMIN = weather_data$`tmin..deg.c.`, RAIN = weather_data$`prcp..mm.day.`, SRAD = weather_data$srad_mj)
  weather_validate_daily_forcing(check, sprintf("%d-01-01", start_year), sprintf("%d-12-31", end_year), allow_temperature_inversion = TRUE)
  wth_header <- sprintf(
    "$WEATHER DATA: DayMet Data (Point ID: %s)\n%s\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    point_id, .format_wth_station("DMET", latitude, longitude, NULL, tav, amp)
  )
  weather_lines <- with(weather_data, sprintf(
    "%7s%s%s%s%s%s%s%s",
    DATE, .format_wth_value(srad_mj), .format_wth_value(`tmax..deg.c.`), .format_wth_value(`tmin..deg.c.`),
    .format_wth_value(`prcp..mm.day.`), .format_wth_value(t_dew), .format_wth_value(rh_2m), .format_wth_value(wind)))
  weather_lines <- gsub("-99.0", "  -99", weather_lines, fixed = TRUE)
  weather_atomic_write(c(wth_header, weather_lines), file.path(output_dir, sprintf("%s.WTH", point_id)))
}


.daymet_parse_csv_response <- function(response, lat, lon, start_year, end_year) {
  status <- httr::status_code(response)
  body <- httr::content(response, as="text", encoding="UTF-8")
  if (status == 400 && (grepl("outside.*coverage", body, ignore.case=TRUE) || grepl("tile was not found", body, ignore.case=TRUE)))
    stop("Requested point is outside Daymet spatial coverage")
  if (status >= 400) {
    error <- simpleError(sprintf("Daymet HTTP %d for %d-%d: %s", status, start_year, end_year, substr(body,1,160)))
    error$http_status <- status
    stop(error)
  }
  lines <- strsplit(body,"\n",fixed=TRUE)[[1]]
  header <- which(grepl("^year,",trimws(lines),ignore.case=TRUE))[1]
  if (is.na(header)) stop("Daymet response has no CSV header")
  read.csv(text=paste(lines[header:length(lines)],collapse="\n"), check.names=TRUE)
}

.daymet_request_range <- function(lat, lon, start_year, end_year) {
  response <- .http_get("https://daymet.ornl.gov/single-pixel/api/data",
    query=list(lat=lat, lon=lon, vars="dayl,prcp,srad,tmax,tmin,vp",
               start=sprintf("%d-01-01",start_year), end=sprintf("%d-12-31",end_year)),
    httr::timeout(120))
  .daymet_parse_csv_response(response, lat, lon, start_year, end_year)
}

.daymet_request_range_no_srad <- function(lat, lon, start_year, end_year) {
  response <- .http_get("https://daymet.ornl.gov/single-pixel/api/data",
    query=list(lat=lat, lon=lon, vars="dayl,prcp,tmax,tmin,vp",
               start=sprintf("%d-01-01",start_year), end=sprintf("%d-12-31",end_year)),
    httr::timeout(120))
  df <- .daymet_parse_csv_response(response, lat, lon, start_year, end_year)
  if (!"srad..W.m.2." %in% names(df)) df$srad..W.m.2. <- NA_real_
  df
}

.daymet_download_range <- function(lat, lon, start_year, end_year) {
  result <- tryCatch(.daymet_request_range(lat,lon,start_year,end_year), error=function(e)e)
  if (!inherits(result,"error")) return(result)
  if (start_year < end_year && !is.null(result$http_status) && result$http_status >= 500) {
    message(sprintf("Daymet HTTP %d for %d-%d; retrying individual years at the same coordinates",result$http_status,start_year,end_year))
    frames <- list()
    for (year in seq.int(start_year, end_year)) {
      yr_res <- tryCatch(
        .provider_retry(function() .daymet_request_range(lat, lon, year, year)),
        error = function(e) e
      )
      if (!inherits(yr_res, "error")) {
        frames[[length(frames) + 1L]] <- yr_res
        next
      }
      # Only for the server's own failure: an outage must not replace Daymet radiation
      # with an estimate.
      if (!inherits(yr_res, "dssat_connectivity_error") && (length(frames) > 0L || year >= 2025L)) {
        fb <- tryCatch(.daymet_request_range_no_srad(lat, lon, year, year), error = function(e) NULL)
        if (!is.null(fb) && nrow(fb) > 0L) {
          warning(sprintf("Daymet year %d lacked srad; recovered without srad at (%.6f, %.6f) for Bristow-Campbell estimation", year, lat, lon), call. = FALSE)
          frames[[length(frames) + 1L]] <- fb
          next
        }
      }
      stop(yr_res)
    }
    return(do.call(rbind, frames))
  }
  if (classify_provider_error(result)=="no_data") stop(result)
  if (start_year == end_year && start_year >= 2025L && !is.null(result$http_status) &&
      result$http_status >= 500 && !.provider_transient(result)) {
    fb <- tryCatch(.daymet_request_range_no_srad(lat, lon, start_year, start_year), error = function(e) NULL)
    if (!is.null(fb) && nrow(fb) > 0L) return(fb)
  }
  .provider_retry(function() .daymet_request_range(lat,lon,start_year,end_year))
}
