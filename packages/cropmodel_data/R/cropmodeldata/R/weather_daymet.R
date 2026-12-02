# File: weather_daymet.R


# Wrap all your existing Daymet logic in a function
process_weather_daymet <- function(shapefile, start_year, end_year, output_dir, 
                                   id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_daymet")
  
  message(sprintf("--- Starting DAYMET Download (Years: %d-%d) ---", start_year, end_year))
  
  # Check for current year, which Daymet does NOT support
  current_year <- lubridate::year(Sys.Date())
  if(end_year >= current_year) {
    message(sprintf("WARNING: Daymet data is not available for the current year (%d).", current_year))
    message(sprintf("Adjusting end year to %d.", current_year - 1))
    end_year <- current_year - 1
  }
  
  n_cores <- as.integer(n_cores)
  if (is.na(n_cores) || n_cores < 1) {
    stop("n_cores must be a positive integer.")
  }

  if (n_cores == 1) {
    # Keep single-core runs in the current R process so local mocks and test
    # fixtures are visible. This also avoids unnecessary worker startup.
    foreach::registerDoSEQ()
    message("Registered sequential backend for Daymet download.")
  } else {
    cl <- parallel::makeCluster(n_cores)
    # Safety net: release the cluster even if the download errors out before the
    # explicit stopCluster() below. try() keeps it harmless on the normal path.
    on.exit(try(parallel::stopCluster(cl), silent = TRUE), add = TRUE)
    doParallel::registerDoParallel(cl)
    message(sprintf("Registered %d cores for parallel Daymet download.", n_cores))
  }
  
  # Extract coordinates and IDs robustly
  coords_list <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords_list$ids
  lats <- coords_list$lats
  lons <- coords_list$lons
  
  leap_years <- seq(start_year, end_year)[lubridate::leap_year(seq(start_year, end_year))]
  
  # This is your exact code from STEP 2, just inside a function
  outcomes <- foreach(i = 1:nrow(shapefile), .export = c(".format_wth_value", ".weather_wind_run", "weather_validate_daily_forcing", "weather_atomic_write"), .packages = c("daymetr", "lubridate")) %dopar% {
    
    latitude <- lats[i]
    longitude <- lons[i]
    point_id <- ids[i]
    output_file <- file.path(output_dir, sprintf("%s.WTH", point_id))
    
    if (file.exists(output_file)) {
      return(NULL)
    }
    
    tryCatch({
      daymet_data <- list(data = cropmodeldata:::.daymet_download_range(latitude, longitude, start_year, end_year))

      weather_data <- daymet_data$data
      
      # Calculate TAV and AMP
      weather_data$t_avg <- (weather_data$`tmax..deg.c.` + weather_data$`tmin..deg.c.`) / 2
      tav <- mean(weather_data$t_avg)
      
      weather_data$month <- lubridate::month(as.Date(weather_data$yday - 1, origin = paste0(weather_data$year, "-01-01")))
      monthly_temps <- aggregate(t_avg ~ year + month, data = weather_data, FUN = mean)
      annual_amps <- aggregate(t_avg ~ year, data = monthly_temps, FUN = function(x) max(x) - min(x))
      amp <- mean(annual_amps$t_avg)
      
      # Calculate other weather variables
      weather_data$srad_mj <- (weather_data$`srad..W.m.2.` * weather_data$`dayl..s.`) / 1000000
      vp_Pa <- weather_data$`vp..Pa.`
      weather_data$t_dew <- (237.3 * log(vp_Pa / 611.2)) / (17.27 - log(vp_Pa / 611.2))
      es_Pa <- 611.2 * exp((17.67 * weather_data$t_avg) / (weather_data$t_avg + 243.5))
      weather_data$rh_2m <- 100 * (vp_Pa / es_Pa)
      weather_data$rh_2m[weather_data$rh_2m > 100] <- 100
      weather_data$wind <- -99
      weather_data$DATE <- sprintf("%d%03d", weather_data$year, weather_data$yday)
      
      # Handle Leap Years
      for (year in leap_years) {
        if(year %in% weather_data$year) {
          leap_day <- weather_data[weather_data$year == year & weather_data$yday == 365, ]
          if (nrow(leap_day) > 0) {
            leap_day$yday <- 366
            leap_day$DATE <- sprintf("%d366", year)
            weather_data <- rbind(weather_data, leap_day)
          }
        }
      }
      
      weather_data <- weather_data[order(weather_data$year, weather_data$yday), ]
      if (any(is.na(weather_data$srad_mj))) {
        bc_srad <- cropmodeldata::estimate_srad_bristow_campbell(
          weather_data$DATE,
          weather_data$`tmax..deg.c.`,
          weather_data$`tmin..deg.c.`,
          latitude
        )
        miss_srad <- is.na(weather_data$srad_mj)
        weather_data$srad_mj[miss_srad] <- bc_srad[miss_srad]
      }
      
      check <- data.frame(DATE = weather_data$DATE, TMAX = weather_data$`tmax..deg.c.`, TMIN = weather_data$`tmin..deg.c.`, RAIN = weather_data$`prcp..mm.day.`, SRAD = weather_data$srad_mj)
      weather_validate_daily_forcing(check, sprintf("%d-01-01", start_year), sprintf("%d-12-31", end_year), allow_temperature_inversion = TRUE)
      # Format and write the .WTH file
      wth_header <- sprintf(
        "$WEATHER DATA: DayMet Data (Point ID: %s)\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n DMET  %8.4f %9.4f   -99 %5.1f %5.1f   -99   -99\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
        point_id, latitude, longitude, tav, amp
      )

      # Shared formatting preserves the DSSAT separator and checks width.

      weather_lines <- with(weather_data, {
        sprintf(
          "%7s%s%s%s%s%s%s%s",
          DATE, .format_wth_value(srad_mj), .format_wth_value(`tmax..deg.c.`), .format_wth_value(`tmin..deg.c.`),
          .format_wth_value(`prcp..mm.day.`), .format_wth_value(t_dew), .format_wth_value(rh_2m), .format_wth_value(wind))
      })
      
      weather_lines <- gsub("-99.0", "  -99", weather_lines, fixed = TRUE)
      wth_content <- c(wth_header, weather_lines)
      weather_atomic_write(wth_content, output_file)
      list(point_id = point_id, status = "success", reason = "")
      
    },  
    error = function(e) {
      error_message <- sprintf(
        "\n--- ERROR on task %d ---\nFailed to process point ID: %s\nCoords: Lat: %.3f, Lon: %.3f\nOriginal error: %s\n",
        i, point_id, latitude, longitude, conditionMessage(e)
      )
      cat(error_message)
      write(error_message, file = log_file, append = TRUE)
      text <- conditionMessage(e)
      status <- if (grepl("outside.*coverage", text, ignore.case = TRUE)) "outside_coverage" else cropmodeldata:::classify_provider_error(e)
      list(point_id = point_id, status = status, reason = text)
    })
  } # End foreach loop
  for (outcome in outcomes) if (!is.null(outcome)) do.call(record_provider_outcome, c(list(output_dir = output_dir), outcome))
  
  if (exists("cl", inherits = FALSE)) {
    parallel::stopCluster(cl)
  }
  message(sprintf("\nDaymet processing complete. Check the '%s' directory.\n", output_dir))
}


.daymet_parse_csv_response <- function(response, lat, lon, start_year, end_year) {
  status <- httr::status_code(response)
  body <- httr::content(response, as="text", encoding="UTF-8")
  if (status == 400 && (grepl("outside.*coverage", body, ignore.case=TRUE) || grepl("tile was not found", body, ignore.case=TRUE)))
    stop("Requested point is outside Daymet spatial coverage")
  if (status >= 400) {
    error <- simpleError(sprintf("Daymet HTTP %d at %.6f,%.6f for %d-%d: %s", status, lat, lon, start_year, end_year, substr(body,1,160)))
    error$http_status <- status
    stop(error)
  }
  lines <- strsplit(body,"\n",fixed=TRUE)[[1]]
  header <- which(grepl("^year,",trimws(lines),ignore.case=TRUE))[1]
  if (is.na(header)) stop("Daymet response has no CSV header")
  read.csv(text=paste(lines[header:length(lines)],collapse="\n"), check.names=TRUE)
}

.daymet_request_range <- function(lat, lon, start_year, end_year) {
  response <- httr::GET("https://daymet.ornl.gov/single-pixel/api/data",
    query=list(lat=lat, lon=lon, vars="dayl,prcp,srad,tmax,tmin,vp",
               start=sprintf("%d-01-01",start_year), end=sprintf("%d-12-31",end_year)),
    httr::timeout(120))
  .daymet_parse_csv_response(response, lat, lon, start_year, end_year)
}

.daymet_request_range_no_srad <- function(lat, lon, start_year, end_year) {
  response <- httr::GET("https://daymet.ornl.gov/single-pixel/api/data",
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
      if (length(frames) > 0L || year >= 2025L) {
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
  if (start_year == end_year && start_year >= 2025L && !is.null(result$http_status) && result$http_status >= 500) {
    fb <- tryCatch(.daymet_request_range_no_srad(lat, lon, start_year, start_year), error = function(e) NULL)
    if (!is.null(fb) && nrow(fb) > 0L) return(fb)
  }
  .provider_retry(function() .daymet_request_range(lat,lon,start_year,end_year))
}
