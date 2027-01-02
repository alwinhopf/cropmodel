# Shared helper: replace a weather frame's RAIN column from daily rainfall.

merge_rainfall_into_weather <- function(weather_data, rainfall,
                                        date_col = "DATE", rain_col = "RAIN") {
  if (is.null(rainfall) || length(rainfall) == 0) {
    return(list(weather_data = weather_data, n_replaced = 0L))
  }
  if (is.null(names(rainfall))) {
    stop("rainfall must be a named vector keyed by DSSAT DATE codes (YYYYDOY).",
         call. = FALSE)
  }
  idx <- match(as.character(weather_data[[date_col]]), names(rainfall))
  hit <- !is.na(idx)
  if (any(hit)) {
    weather_data[[rain_col]] <- as.numeric(weather_data[[rain_col]])
    weather_data[[rain_col]][hit] <- as.numeric(rainfall[idx[hit]])
  }
  list(weather_data = weather_data, n_replaced = sum(hit))
}

# Write .WTH files from NASA POWER with all rain taken from local NetCDF files.
#
# A point without a complete rain series is logged and skipped; it never keeps POWER
# rain. Mirrors weather_rainfall_merge.py:replace_power_rain.
.replace_power_rain <- function(shapefile, start_year, end_year, output_dir, id_col, lat_col, lon_col,
                                n_cores, log_file, nc_dir, tokens, name, insi) {
  provider_prepare_output(output_dir, name)
  message(sprintf("--- Starting NASA-POWER + %s Processing (Years: %d-%d) ---", name, start_year, end_year))
  paths <- weather_find_nc_files(nc_dir, tokens)
  if (!length(paths)) stop(sprintf("%s rainfall NetCDF not found in %s", name, nc_dir))
  period <- .published_period(start_year, end_year, 2)
  complete <- function(path, start, end) is_wth_valid(path, start_date = start, end_date = end,
    required_columns = c("SRAD", "TMAX", "TMIN", "RAIN"), allow_temperature_inversion = TRUE)
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2], complete)
  if (!nrow(points)) return(invisible(NULL))
  pts <- terra::vect(points[c("lon", "lat")], geom = c("lon", "lat"), crs = "EPSG:4326")
  years <- as.integer(format(period, "%Y"))
  rain <- weather_extract_netcdf_series(paths, points$id, pts, years[1], years[2], "rain")
  days <- format(seq(period[1], period[2], by = "day"), "%Y%j")
  usable <- vapply(seq_len(nrow(points)), function(k) {
    series <- rain[[points$id[k]]]
    if (!length(series)) record_provider_outcome(output_dir, points$id[k], "no_data",
                                                 sprintf("No %s rain at this point", name))
    values <- series[days]
    good <- length(values) == length(days) && all(is.finite(values)) && all(values >= 0)
    if (!good) .log_point_failure(log_file, points$id[k], points$lat[k], points$lon[k],
      simpleError(sprintf("Incomplete or invalid %s replacement rainfall", name)))
    good
  }, logical(1))
  .power_write_points(points[usable, , drop = FALSE], period[1], period[2], output_dir, n_cores, log_file,
    list(source = sprintf("NASA-POWER + %s rain (100%% replacement)", name), insi = insi,
         tag = paste0("NASA_POWER_", name), replace_all = TRUE), rain = rain)
  message(sprintf("\nNASA-POWER + %s processing complete. Check '%s'.\n", name, output_dir))
  invisible(NULL)
}
