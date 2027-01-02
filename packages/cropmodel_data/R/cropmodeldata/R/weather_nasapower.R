# File: weather_nasapower.R
# NASA POWER daily weather, and the writer shared by the hybrids that replace its rain.
# Mirrors weather_nasapower.py.

.power_parameters <- c(
  TMAX = "T2M_MAX",           # Max Temp (C)
  TMIN = "T2M_MIN",           # Min Temp (C)
  SRAD = "ALLSKY_SFC_SW_DWN", # Solar Radiation (MJ/m^2/day)
  RAIN = "PRECTOTCORR",       # Precipitation (mm/day)
  TDEW = "T2MDEW",            # Dewpoint Temp (C)
  RH2M = "RH2M",              # Relative Humidity (%)
  WIND = "WS2M"               # Wind speed at 2 m height (m/s)
)

# Index of the grid cell holding each value; NA within 0.0005 degrees of a cell edge.
.cell_index <- function(value, width, edge) {
  position <- (value - edge) / width
  cell <- floor(position)
  ifelse(pmin(position - cell, cell + 1 - position) * width < 5e-4, NA, cell)
}

# Key shared by points that receive identical NASA POWER data.
#
# POWER serves the value of the grid cell holding the point: 0.5 x 0.625 degrees for
# meteorology (centred on multiples) and 1 x 1 degree for solar radiation. A point within
# 0.0005 degrees of a cell edge keeps its own key, so the server alone decides which side
# it belongs to.
.power_cell <- function(lat, lon) {
  cells <- cbind(.cell_index(lat, .5, .25), .cell_index(lon, .625, .3125), .cell_index(lat, 1, 0), .cell_index(lon, 1, 0))
  ifelse(rowSums(is.na(cells)) > 0, sprintf("%.10f %.10f", lat, lon),
         paste(cells[, 1], cells[, 2], cells[, 3], cells[, 4], sep = "_"))
}

# Daily POWER weather at one place, with DSSAT column names and wind in m/s.
.power_daily <- function(lat, lon, start, end) {
  # nasapower gives up after 10 s by default; a long period takes the server longer.
  old <- options(nasapower.timeout = getOption("nasapower.timeout", 180L),
                 nasapower.timeout.connect = getOption("nasapower.timeout.connect", 30L))
  on.exit(options(old))
  data <- .provider_retry(function() nasapower::get_power(
    community = "AG", lonlat = c(lon, lat), pars = unname(.power_parameters),
    dates = as.character(as.Date(c(start, end))), temporal_api = "DAILY"))
  if (!nrow(data)) stop("No data returned from NASA-POWER.")
  weather <- data.frame(DATE = sprintf("%d%03d", as.integer(data$YEAR), as.integer(data$DOY)),
                        YEAR = data$YEAR, MM = data$MM)
  for (name in names(.power_parameters)) weather[[name]] <- data[[.power_parameters[[name]]]]
  weather
}

# Write one .WTH file per point; points in one POWER grid cell share a request.
#
# `points` is a data frame with id, lat and lon. `rain` may hold daily rain by point id,
# named by DATE code. `style` is a list with
#   source, insi, tag       labels for the header, the station code and the repair log
#   rain_label, rain_name   header wording for rain that replaces POWER's where available
#   replace_all             rain must be complete; POWER's rain is never used
# A failing point is logged and skipped; an outage stops the run.
.power_write_points <- function(points, start, end, output_dir, n_cores, log_file, style, rain = NULL) {
  if (!nrow(points)) return(invisible(NULL))
  cells <- lapply(split(points, .power_cell(points$lat, points$lon)), function(members) {
    list(points = members, rain = rain[members$id], start = start, end = end,
         output_dir = output_dir, log_file = log_file, style = style)
  })
  .provider_map(unname(cells), .power_write_cell, n_cores)
  invisible(NULL)
}

.power_write_cell <- function(cell) {
  shared <- NULL
  for (k in seq_len(nrow(cell$points))) {
    id <- cell$points$id[k]; lat <- cell$points$lat[k]; lon <- cell$points$lon[k]
    tryCatch({
      weather <- .hybrid_cached_power(cell$output_dir, id, lat, lon, cell$start, cell$end)
      if (is.null(weather)) {
        if (is.null(shared)) shared <- .power_daily(lat, lon, cell$start, cell$end)
        weather <- shared
      } else {
        weather$WIND <- weather$WIND / 86.4      # the cached file holds km/day
      }
      .power_write_point(weather, id, lat, lon, cell$rain[[id]], cell)
    }, error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      .log_point_failure(cell$log_file, id, lat, lon, e)
    })
  }
}

.power_write_point <- function(weather, id, lat, lon, rain, options) {
  style <- options$style
  note <- ""
  if (isTRUE(style$replace_all)) {
    weather$RAIN <- as.numeric(rain[weather$DATE])
  } else if (!is.null(style$rain_label)) {
    merged <- merge_rainfall_into_weather(weather, rain)
    weather <- merged$weather_data
    note <- if (merged$n_replaced > 0) {
      sprintf(" [%s where available, %d days; NASA-POWER otherwise]", style$rain_label, merged$n_replaced)
    } else sprintf(" [NASA-POWER (%s unavailable here)]", style$rain_name)
  }
  # NASA POWER occasionally returns a true NA rather than its documented -999 sentinel.
  # Keep the WTH numeric so it can be validated, repaired (when enabled), or rejected.
  weather <- .normalize_weather_missing_values(
    weather, point_id = id, output_file = file.path(options$output_dir, paste0(id, ".WTH")),
    output_dir = options$output_dir, source_label = style$tag)
  trimmed <- if (isTRUE(style$replace_all)) list(data = weather, end = options$end) else
    .weather_trim_latency(weather, options$end)
  weather_validate_daily_forcing(trimmed$data, options$start, trimmed$end, allow_temperature_inversion = TRUE)
  weather_write_wth(trimmed$data, id, lat, lon, options$output_dir, insi = style$insi,
                    allow_temperature_inversion = TRUE,
                    title = sprintf("%s (Point ID: %s)%s", style$source, id, note))
}

.log_point_failure <- function(log_file, id, lat, lon, error) {
  text <- sprintf("\n--- ERROR ---\nFailed to process point ID: %s\nCoords: Lat: %.3f, Lon: %.3f\nError: %s\n",
                  id, lat, lon, conditionMessage(error))
  cat(text)
  tryCatch(write(text, file = log_file, append = TRUE), error = function(...) NULL)
}

# Points of a shapefile or data frame as a data frame with id, lat and lon, leaving out
# those whose .WTH file already covers the period.
.pending_points <- function(shapefile, id_col, lat_col, lon_col, output_dir, start, end,
                            current = .weather_file_current) {
  coords <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  points <- data.frame(id = coords$ids, lat = coords$lats, lon = coords$lons, stringsAsFactors = FALSE)
  done <- vapply(file.path(output_dir, paste0(points$id, ".WTH")), current, logical(1),
                 start = start, end = end)
  points[!done, , drop = FALSE]
}

process_weather_nasapower <- function(shapefile, start_year, end_year, output_dir,
                                      id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_nasapower")
  message(sprintf("--- Starting NASA-POWER Download (Years: %d-%d) ---", start_year, end_year))
  period <- .published_period(start_year, end_year, 2)
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])
  .power_write_points(points, period[1], period[2], output_dir, n_cores, log_file,
                      list(source = "NASA-POWER", insi = "NASA", tag = "NASA_POWER"))
  message(sprintf("\nNASA-POWER processing complete. Check the '%s' directory.\n", output_dir))
}
