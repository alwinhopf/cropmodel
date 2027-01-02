# gridMET daily weather for the contiguous United States. Points are extracted in chunks
# to bound memory (>10,000 points). Mirrors weather_gridmet.py.

# The former address www.northwestknowledge.net/metdata/data/ now answers 404.
.gridmet_url <- function(variable, year) {
  template <- as.character(.cropmodeldata_config_get("weather.gridmet.url_template",
    "https://thredds.northwestknowledge.net/thredds/fileServer/MET/{variable}/{variable}_{year}.nc"))
  gsub("{year}", year, gsub("{variable}", variable, template, fixed = TRUE), fixed = TRUE)
}

# THREDDS cuts an area out of the same files. A subset is not compressed, so it is only
# quicker than the full file (about 55 MB) up to roughly this many 1/24 degree cells.
.gridmet_subset_url <- "https://thredds.northwestknowledge.net/thredds/ncss/grid/MET/%s/%s_%d.nc"
.gridmet_max_subset_cells <- 20000
.gridmet_extent <- c(south = 25.0459, north = 49.4209, west = -124.7876, east = -67.0374)
.gridmet_nc_names <- c(
  tmmn = "air_temperature", tmmx = "air_temperature", pr = "precipitation_amount",
  vs = "wind_speed", rmin = "relative_humidity", rmax = "relative_humidity",
  srad = "surface_downwelling_shortwave_flux_in_air")

# Newest day in a gridMET NetCDF, or NA when it cannot be read. Reads the first and the
# last day, so a truncated file never enters the cache.
.gridmet_last_day <- function(path) {
  if (!file.exists(path) || file.size(path) == 0) return(as.Date(NA))
  tryCatch({
    r <- suppressWarnings(terra::rast(path))
    e <- terra::ext(r)
    invisible(terra::extract(r[[c(1, terra::nlyr(r))]], matrix(c((e[1] + e[2]) / 2, (e[3] + e[4]) / 2), ncol = 2)))
    max(.gridmet_calendar(path, terra::nlyr(r)))
  }, error = function(e) {
    message(sprintf("  Invalid/corrupt NetCDF cache file %s: %s", basename(path), conditionMessage(e)))
    as.Date(NA)
  })
}

.gridmet_valid_netcdf <- function(path) !is.na(.gridmet_last_day(path))

# Whole-degree N, S, W, E around the points, or NULL to use the full file.
#
# Whole degrees let later runs on the same area reuse the cached subset. NULL means that
# the area is too large for a subset to be quicker, that no point is on the grid, or that
# another server is configured.
.gridmet_box <- function(lats, lons) {
  custom <- .gridmet_url("{variable}", "{year}") !=
    "https://thredds.northwestknowledge.net/thredds/fileServer/MET/{variable}/{variable}_{year}.nc"
  inside <- lats >= .gridmet_extent[["south"]] & lats <= .gridmet_extent[["north"]] &
    lons >= .gridmet_extent[["west"]] & lons <= .gridmet_extent[["east"]]
  if (custom || !any(inside)) return(NULL)
  pad <- 0.05                                        # more than half a 1/24 degree cell
  box <- c(ceiling(max(lats[inside]) + pad), floor(min(lats[inside]) - pad),
           floor(min(lons[inside]) - pad), ceiling(max(lons[inside]) + pad))
  if ((box[1] - box[2]) * (box[4] - box[3]) * 24^2 > .gridmet_max_subset_cells) return(NULL)
  box
}

# Cache path for `box`: an existing subset that covers it, or its own name.
.gridmet_cached_subset <- function(cache_dir, variable, year, box) {
  for (path in sort(list.files(cache_dir, sprintf("^%s_%d_box_.*[.]nc$", variable, year), full.names = TRUE))) {
    have <- .gridmet_path_box(path)
    if (length(have) == 4L && !anyNA(have) && have[1] >= box[1] && have[2] <= box[2] &&
        have[3] <= box[3] && have[4] >= box[4]) return(path)
  }
  file.path(cache_dir, sprintf("%s_%d_box_%s.nc", variable, year, paste(box, collapse = "_")))
}

.gridmet_path_box <- function(path) {
  suppressWarnings(as.numeric(strsplit(sub("[.]nc$", "", sub(".*_box_", "", basename(path))), "_")[[1]]))
}

# Local path of one variable and year up to `last_day`; NULL when not published yet. A
# small area is fetched as a subset. An outage raises. `task` is a list, for .provider_map.
.download_gridmet <- function(task) {
  dest <- file.path(task$cache_dir, sprintf("%s_%d.nc", task$variable, task$year))
  url <- .gridmet_url(task$variable, task$year)
  if (!is.null(task$box) && !file.exists(dest)) {
    dest <- .gridmet_cached_subset(task$cache_dir, task$variable, task$year, task$box)
    box <- .gridmet_path_box(dest)
    url <- httr::modify_url(sprintf(.gridmet_subset_url, task$variable, task$variable, task$year), query = list(
      var = .gridmet_nc_names[[task$variable]], north = box[1], south = box[2], west = box[3], east = box[4],
      temporal = "all", accept = "netcdf"))
  }
  if (!file.exists(dest)) message(sprintf("  Downloading %s...", basename(dest)))
  .period_file(url, dest, .gridmet_last_day, sprintf("%d-01-01", task$year), task$last_day)
}

process_weather_gridmet <- function(shapefile, start_year, end_year, output_dir,
                                    id_col, lat_col, lon_col, n_cores, log_file,
                                    gridmet_cache_dir, chunk_size = 3000) {
  provider_prepare_output(output_dir, "process_weather_gridmet")
  message(sprintf("--- Starting GridMET Download (Years: %d-%d) ---", start_year, end_year))

  # --- 1. Period and points still to do ---
  period <- .published_period(start_year, end_year, 2)
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])
  if (!nrow(points)) {
    message("All GridMET weather files already exist.")
    return(invisible(NULL))
  }

  # --- 2. Download ---
  variables <- c(TMIN = "tmmn", TMAX = "tmmx", RAIN = "pr", SRAD = "srad", WIND = "vs", RHMIN = "rmin", RHMAX = "rmax")
  dir.create(gridmet_cache_dir, recursive = TRUE, showWarnings = FALSE)
  box <- .gridmet_box(points$lat, points$lon)
  years <- seq.int(as.integer(format(period[1], "%Y")), as.integer(format(period[2], "%Y")))
  tasks <- list()
  for (variable in variables) for (year in years) {
    tasks[[length(tasks) + 1L]] <- list(variable = variable, year = year, cache_dir = gridmet_cache_dir, box = box,
                                        last_day = min(period[2], as.Date(sprintf("%d-12-31", year))))
  }
  message(sprintf("Fetching %d GridMET files%s...", length(tasks), if (is.null(box)) "" else " (only the area of the points)"))
  paths <- .provider_map(tasks, .download_gridmet, min(as.integer(n_cores), 8L))
  names(paths) <- vapply(tasks, function(task) paste(task$variable, task$year), character(1))
  published <- period[2]
  for (k in seq_along(tasks)) {
    if (is.null(paths[[k]])) {                       # the new year is not published yet
      published <- min(published, as.Date(sprintf("%d-12-31", tasks[[k]]$year - 1L)))
    } else if (tasks[[k]]$year == max(years)) {
      published <- min(published, .gridmet_last_day(paths[[k]]))
    }
  }
  if (published < period[2]) {
    if (Sys.Date() - published > .weather_latency_days)
      stop(sprintf("GridMET ends on %s; %s was requested", published, period[2]))
    if (published < period[1]) stop("GridMET has not published any day of ", start_year, " yet")
    message(sprintf("NOTICE: GridMET is published up to %s; the files end there.", published))
  }
  days <- seq(period[1], published, by = "day")
  years <- unique(as.integer(format(days, "%Y")))

  # --- 3. Cell numbers. Files can cover different areas (full file or a cached subset). ---
  xy <- as.matrix(points[c("lon", "lat")])
  known_grids <- new.env(parent = emptyenv())
  cells_of <- function(r) {
    grid <- paste(c(as.vector(terra::ext(r)), dim(r)[1:2]), collapse = " ")
    if (is.null(known_grids[[grid]])) known_grids[[grid]] <- terra::cellFromXY(r, xy)
    known_grids[[grid]]
  }
  outside <- is.na(cells_of(terra::rast(paths[[paste("tmmn", years[1])]])))
  for (id in points$id[outside])
    record_provider_outcome(output_dir, id, "outside_coverage", "Point outside GRIDMET grid")
  if (any(outside))
    message(sprintf("WARNING: %d points fall outside the GridMET coverage area. They will be skipped.", sum(outside)))

  # --- 4. Extract and write one chunk of points at a time, to bound memory ---
  wanted <- which(!outside)
  chunks <- split(wanted, (seq_along(wanted) - 1L) %/% chunk_size)
  message(sprintf("\n--- Processing %d points in %d chunks (Chunk Size: %d) ---", length(wanted), length(chunks), chunk_size))
  for (chunk in chunks) {
    data <- lapply(variables, function(variable) {
      do.call(cbind, lapply(years, function(year) {
        path <- paths[[paste(variable, year)]]
        r <- terra::rast(path)
        selected <- match(days[format(days, "%Y") == year], .gridmet_calendar(path, terra::nlyr(r)))
        if (anyNA(selected)) stop(sprintf("Incomplete GridMET %s calendar for %d", variable, year))
        .gridmet_extract_cells(r, cells_of(r)[chunk])[, selected, drop = FALSE]
      }))
    })
    for (k in seq_along(chunk)) {
      point <- points[chunk[k], ]
      tryCatch(.write_gridmet_point(lapply(data, function(values) values[k, ]), days, point, output_dir),
               error = function(e) .log_point_failure(log_file, point$id, point$lat, point$lon, e))
    }
  }
  message(sprintf("GridMET processing complete. Output: %s", output_dir))
  invisible(NULL)
}

.write_gridmet_point <- function(values, days, point, output_dir) {
  if (anyNA(values$TMIN) || anyNA(values$TMAX)) {
    record_provider_outcome(output_dir, point$id, "no_data", "GridMET cell is masked")
    return(invisible(NULL))
  }
  rhmin <- values$RHMIN; rhmax <- values$RHMAX
  if (any(!is.finite(c(rhmin, rhmax))) || any(rhmin < 0 | rhmax > 100 | rhmin > rhmax)) stop("Invalid GridMET humidity")
  weather <- data.frame(
    DATE = format(days, "%Y%j"), YEAR = as.integer(format(days, "%Y")), MM = as.integer(format(days, "%m")),
    TMIN = values$TMIN - 273.15, TMAX = values$TMAX - 273.15, RAIN = values$RAIN, SRAD = values$SRAD * 0.0864,
    RH2M = (rhmin + rhmax) / 2, WIND = values$WIND)
  # FAO-56 pairing of daily temperature and RH extrema gives vapour pressure.
  pressure <- function(temperature) 6.1094 * exp(17.625 * temperature / (243.04 + temperature))
  ln <- log((pressure(weather$TMIN) * rhmax / 100 + pressure(weather$TMAX) * rhmin / 100) / 2 / 6.1094)
  weather$TDEW <- 243.04 * ln / (17.625 - ln)
  weather_write_wth(weather, point$id, point$lat, point$lon, output_dir, "GridMET (RH: extrema mean; TDEW: derived)",
                    "GMET", wndht = 10, allow_temperature_inversion = TRUE)
}

# Preserve one row per requested point: terra's `r[cells]` drops NA cells.
# Otherwise an out-of-coverage point silently assigns later cells to wrong IDs.
.gridmet_extract_cells <- function(r, cell_ids) {
  valid <- which(!is.na(cell_ids))
  if (!length(valid)) return(matrix(NA_real_, length(cell_ids), terra::nlyr(r)))
  extracted <- as.matrix(r[cell_ids[valid]])
  if (nrow(extracted) != length(valid)) stop("GRIDMET extraction changed the point count")
  values <- matrix(NA_real_, length(cell_ids), ncol(extracted))
  values[valid, ] <- extracted
  values
}

# Decode the file's coordinate, never infer dates from layer count or filename.
.gridmet_calendar <- function(path, layers) {
  nc <- ncdf4::nc_open(path)
  on.exit(ncdf4::nc_close(nc))
  name <- intersect(c("time", "day"), names(nc$dim))[1]
  if (is.na(name)) stop("GridMET file has no time/day coordinate")
  dim <- nc$dim[[name]]
  calendar <- ncdf4::ncatt_get(nc, name, "calendar")
  if (isTRUE(calendar$hasatt) && !calendar$value %in% c("standard", "gregorian", "proleptic_gregorian"))
    stop("Unsupported GridMET calendar")
  units <- dim$units
  if (!grepl("^days since [0-9]{4}-[0-9]{1,2}-[0-9]{1,2}( 00:00:00)?$", units))
    stop("Unsupported GridMET time units: ", units)
  values <- dim$vals
  if (length(values) != layers || any(!is.finite(values)) || any(values != floor(values)))
    stop("Invalid GridMET time coordinate")
  dates <- as.Date(values, origin = strsplit(sub("^days since ", "", units), " ")[[1]][1])
  if (anyNA(dates) || anyDuplicated(dates)) stop("Invalid GridMET time coordinate")
  dates
}

.gridmet_calc_amp <- function(wth) {
  # DSSAT STEMP divides TAMP by two internally: write the full annual range.
  .wth_tav_amp(as.integer(format(wth$DATE, "%Y")), as.integer(format(wth$DATE, "%m")),
               (wth$TMAX + wth$TMIN) / 2)[["amp"]]
}
