MSWX_WEATHER_VARS <- list(
  TMAX = list(tokens = c("tmax", "tasmax"), kind = "temp", required = TRUE),
  TMIN = list(tokens = c("tmin", "tasmin"), kind = "temp", required = TRUE),
  TMEAN = list(tokens = c("temp", "tas"), kind = "temp", required = FALSE),
  RAIN = list(tokens = c("precip", "pr", "mswx"), kind = "rain", required = TRUE),
  SRAD = list(tokens = c("srad", "rsds", "shortwave"), kind = "srad", required = TRUE),
  WIND = list(tokens = c("wind", "sfcwind"), kind = "wind", required = FALSE),
  RH2M = list(tokens = c("rh", "hurs"), kind = "rh", required = FALSE)
)

process_weather_mswx <- function(shapefile, start_year, end_year, output_dir,
                                 id_col, lat_col, lon_col, n_cores, log_file,
                                 mswx_nc_dir) {
  provider_prepare_output(output_dir, "process_weather_mswx")
  message(sprintf("--- Starting MSWX Processing (Years: %d-%d) ---", start_year, end_year))
  written <- process_local_netcdf_weather(shapefile, start_year, end_year, output_dir,
                                          id_col, lat_col, lon_col, log_file,
                                          mswx_nc_dir, MSWX_WEATHER_VARS, "MSWX", "MSWX")
  message(sprintf("\nMSWX processing complete: %d point(s) written.\n", written))
}
