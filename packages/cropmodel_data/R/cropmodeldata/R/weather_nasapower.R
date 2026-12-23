# File: weather_nasapower.R

# Define the function with the *exact same arguments* as the Daymet one
process_weather_nasapower <- function(shapefile, start_year, end_year, output_dir,
                                      id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_nasapower")
  
  message(sprintf("--- Starting NASA-POWER Download (Years: %d-%d) ---", start_year, end_year))
  
  # --- Handle Date Ranges ---
  start_date_str <- paste0(start_year, "-01-01")
  
  # Check if end_year is the current year. If so, use today's date.
  current_year <- lubridate::year(Sys.Date())
  if (end_year == current_year) {
    # NASA-POWER data is usually available up to a day or two ago.
    end_date_str <- as.character(Sys.Date() - 2)
    message(sprintf("End year is current year. Fetching data up to: %s", end_date_str))
  } else {
    end_date_str <- paste0(end_year, "-12-31")
  }

  n_cores <- as.integer(n_cores)
  if (is.na(n_cores) || n_cores < 1) {
    stop("n_cores must be a positive integer.")
  }

  if (n_cores == 1) {
    # Keep single-core runs in the current R process so local mocks and test
    # fixtures are visible. This also avoids unnecessary worker startup.
    foreach::registerDoSEQ()
    message("Registered sequential backend for NASA-POWER download.")
  } else {
    cl <- parallel::makeCluster(n_cores)
    # Safety net: release the cluster even if the download errors out before the
    # explicit stopCluster() below. try() keeps it harmless on the normal path.
    on.exit(try(parallel::stopCluster(cl), silent = TRUE), add = TRUE)
    doParallel::registerDoParallel(cl)
    message(sprintf("Registered %d cores for parallel NASA-POWER download.", n_cores))
  }
  
  # Extract coordinates and IDs robustly
  coords_list <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords_list$ids
  lats <- coords_list$lats
  lons <- coords_list$lons
  
  # Define the DSSAT variables from NASA-POWER
  nasa_params <- c(
    "T2M_MAX",           # Max Temp (C)
    "T2M_MIN",           # Min Temp (C)
    "ALLSKY_SFC_SW_DWN", # Solar Radiation (MJ/m^2/day)
    "PRECTOTCORR",       # Precipitation (mm/day)
    "T2MDEW",            # Dewpoint Temp (C)
    "RH2M",              # Relative Humidity (%)
    "WS2M"               # Wind speed at 2 m height (m/s)
  )
  
  foreach(i = 1:nrow(shapefile), .export = c(".format_wth_value", ".weather_wind_run", "weather_validate_daily_forcing", "weather_atomic_write", ".weather_trim_latency", ".weather_file_current", ".weather_latency_days", "is_wth_valid"), .packages = c("nasapower", "lubridate", "dplyr")) %dopar% {
    
    latitude  <- lats[i]
    longitude <- lons[i]
    point_id  <- ids[i]
    output_file <- file.path(output_dir, sprintf("%s.WTH", point_id))
    
    if (.weather_file_current(output_file, start_date_str, end_date_str)) {
      return(NULL)
    }
    
    tryCatch({
      
      # Download NASA-POWER data
      power_data <- cropmodeldata:::.provider_retry(function() nasapower::get_power(
        community    = "AG",
        lonlat       = c(longitude, latitude),
        pars         = nasa_params,
        dates        = c(start_date_str, end_date_str),
        temporal_api = "DAILY"
      ))
      
      # Check if data is empty
      if (nrow(power_data) == 0) {
        stop("No data returned from NASA-POWER.")
      }
      
      # Rename and format
      weather_data <- power_data %>%
        dplyr::rename(
          SRAD = ALLSKY_SFC_SW_DWN,
          TMAX = T2M_MAX,
          TMIN = T2M_MIN,
          RAIN = PRECTOTCORR,
          TDEW = T2MDEW,
          RH2M = RH2M,
          WIND = WS2M
        ) %>%
        dplyr::mutate(
          DATE = sprintf("%d%03d", YEAR, DOY)
        ) %>%
        # NASA-POWER uses -999 for missing values
        dplyr::mutate(dplyr::across(dplyr::where(is.numeric), ~ ifelse(. == -999, -99, .)))

      weather_data <- .normalize_weather_missing_values(
        weather_data,
        point_id = point_id,
        output_file = output_file,
        output_dir = output_dir,
        source_label = "NASA_POWER"
      )
      
      trimmed <- .weather_trim_latency(weather_data, end_date_str)
      weather_data <- trimmed$data

      # Calculate TAV and AMP
      weather_data$TAVG <- (weather_data$TMAX + weather_data$TMIN) / 2
      weather_validate_daily_forcing(weather_data, start_date_str, trimmed$end, allow_temperature_inversion = TRUE)
      tav <- mean(weather_data$TAVG, na.rm = TRUE)
      
      monthly_temps <- weather_data %>%
        dplyr::group_by(YEAR, MM) %>%
        dplyr::summarise(TAVG_MON = mean(TAVG, na.rm = TRUE), .groups = "drop")
      
      annual_amps <- monthly_temps %>%
        dplyr::group_by(YEAR) %>%
        dplyr::summarise(AMP_YR = max(TAVG_MON) - min(TAVG_MON), .groups = "drop")
      
      amp <- mean(annual_amps$AMP_YR, na.rm = TRUE)
      
      # Format and write the .WTH file
      wth_header <- sprintf(
        #"$WEATHER DATA: NASA-POWER (Point ID: %s)\n@ INSI      LAT     LONG  ELEV  TAV  AMP REFHT WNDHT\n  NASA %8.4f %9.4f  -99 %5.1f %5.1f   2.0   2.0\n@ DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
        "$WEATHER DATA: NASA-POWER (Point ID: %s)\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n  NASA %8.4f %9.4f   -99 %5.1f %5.1f   2.0   2.0\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
        point_id, latitude, longitude, tav, amp
      )

      # Shared formatting preserves the DSSAT separator and checks width.
      # DSSAT WIND is km/day; provider winds are m/s, converted at serialization.

      weather_lines <- with(weather_data, {
        sprintf(
          "%7s%s%s%s%s%s%s%s",
          DATE, .format_wth_value(SRAD), .format_wth_value(TMAX), .format_wth_value(TMIN),
          .format_wth_value(RAIN), .format_wth_value(TDEW), .format_wth_value(RH2M), .format_wth_value(.weather_wind_run(WIND)))
      })
      
      weather_lines <- gsub("-99.0", "  -99", weather_lines, fixed = TRUE)
      wth_content   <- c(wth_header, weather_lines)
      weather_atomic_write(wth_content, output_file)
      
    },
    error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      error_message <- sprintf(
        "\n--- ERROR on task %d ---\nFailed to process point ID: %s\nCoords: Lat: %.3f, Lon: %.3f\nOriginal error: %s\n",
        i, point_id, latitude, longitude, conditionMessage(e)
      )
      cat(error_message)
      write(error_message, file = log_file, append = TRUE)
    })
    
  }  # End foreach loop
  
  if (exists("cl", inherits = FALSE)) {
    parallel::stopCluster(cl)
  }
  message(sprintf("\nNASA-POWER processing complete. Check the '%s' directory.\n", output_dir))
  
}
