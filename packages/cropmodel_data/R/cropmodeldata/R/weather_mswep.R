# Hybrid weather source: NASA-POWER variables + local MSWEP (global) rainfall.

process_weather_mswep <- function(shapefile, start_year, end_year, output_dir,
                                  id_col, lat_col, lon_col, n_cores, log_file,
                                  mswep_nc_dir) {
  .replace_power_rain(shapefile, start_year, end_year, output_dir, id_col, lat_col, lon_col,
                      n_cores, log_file, mswep_nc_dir, c("mswep", "precip", "pr"), "MSWEP", "MSWP")
}
