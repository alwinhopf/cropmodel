# Hybrid weather source: NASA-POWER variables + local APHRODITE (Asia) rainfall.
# APHRODITE core product is gauge-based daily precipitation for monsoon Asia /
# South & SE Asia / Himalaya / Middle East (0.25-0.5 deg, 1951-). Temperature/
# radiation/humidity/wind come from NASA-POWER (CHIRPS/MSWEP hybrid pattern).

process_weather_aphrodite <- function(shapefile, start_year, end_year, output_dir,
                                      id_col, lat_col, lon_col, n_cores, log_file,
                                      aphrodite_nc_dir) {
  provider_prepare_output(output_dir, "process_weather_aphrodite")
  message(sprintf("--- Starting NASA-POWER + APHRODITE Processing (Years: %d-%d) ---", start_year, end_year))
  pts <- sf::st_transform(shapefile, 4326)
  ids <- as.character(sf::st_drop_geometry(pts)[[id_col]])
  p <- weather_find_nc_files(aphrodite_nc_dir, c("aphro", "precip", "rain", "pr"))
  if (!length(p)) stop(sprintf("APHRODITE rainfall NetCDF not found in %s", aphrodite_nc_dir))
  rain <- weather_extract_netcdf_series(p, ids, terra::vect(pts), start_year, end_year, "rain")
  expected <- format(seq(as.Date(sprintf("%d-01-01", start_year)), as.Date(sprintf("%d-12-31", end_year)), by = "day"), "%Y%j")
  for (pid in ids) {
    vals <- rain[[pid]][expected]
    if (length(vals) != length(expected) || any(!is.finite(vals)) || any(vals < 0)) stop("Incomplete or invalid APHRODITE replacement rainfall")
  }
  stage <- tempfile(".hybrid-", tmpdir = output_dir)
  dir.create(stage)
  on.exit(unlink(stage, recursive = TRUE), add = TRUE)
  process_weather_nasapower(shapefile, start_year, end_year, stage, id_col, lat_col, lon_col, n_cores, log_file)
  xy <- sf::st_coordinates(pts)
  for (i in seq_along(ids)) {
    pid <- ids[i]
    f <- file.path(stage, paste0(pid, ".WTH"))
    if (!file.exists(f)) next
    ln <- readLines(f, warn = FALSE)
    rows <- ln[grepl("^\\s*[0-9]{7}\\s+", ln)]
    df <- .weather_repair_parse_daily_rows(rows)
    names(df) <- c("DATE", "SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")
    df$DATE <- as.character(df$DATE)
    for (v in setdiff(names(df), "DATE")) df[[v]] <- as.numeric(df[[v]])
    # Already serialized wind is km/day: convert back to internal m/s once.
    df$WIND[df$WIND >= 0] <- df$WIND[df$WIND >= 0]/86.4
    df$RAIN <- as.numeric(rain[[pid]][df$DATE])
    df$YEAR <- as.integer(substr(df$DATE, 1, 4)); df$MM <- as.integer(format(as.Date(df$DATE, "%Y%j"), "%m"))
    weather_validate_daily_forcing(df, sprintf("%d-01-01", start_year), sprintf("%d-12-31", end_year), allow_temperature_inversion = TRUE)
    weather_write_wth(df, pid, xy[i,2], xy[i,1], output_dir, "NASA-POWER + APHRODITE rain (100% replacement)", "APHR", allow_temperature_inversion = TRUE)
  }
}
