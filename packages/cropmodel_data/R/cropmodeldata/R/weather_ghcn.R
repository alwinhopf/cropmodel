# Weather source: GHCN-Daily station observations (NOAA, live download).
# Snaps each grid point to the nearest station with Tmax/Tmin over the period and
# writes a DSSAT .WTH. SRAD/RH/wind are not core GHCN elements -> written -99.

GHCN_STATIONS_URL <- "https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt"
# NCEI data service: server-side filter by station/period/element, metric units.
GHCN_DATA_SERVICE <- "https://www.ncei.noaa.gov/access/services/data/v1"
# Descriptive UA (good-citizen practice). NCEI also rate-limits by IP, so heavy
# runs should reuse the cache rather than re-query in tight loops.
GHCN_USER_AGENT <- "cropmodeldata/0.4 (DSSAT weather pipeline; research use)"

.ghcn_inventory_eligible <- function(lines, start_year, end_year) {
  sid <- trimws(substr(lines,1,11)); element <- substr(lines,32,35)
  first <- suppressWarnings(as.integer(substr(lines,37,40)))
  last <- suppressWarnings(as.integer(substr(lines,42,45)))
  keep <- !is.na(first) & !is.na(last) & first <= start_year & last >= end_year
  Reduce(intersect, lapply(c("TMAX","TMIN","PRCP"), function(v) unique(sid[keep & element == v])))
}

# Stations with TMAX, TMIN and PRCP over the years, from NOAA's refreshed lists.
.ghcn_load_stations <- function(cache_dir, start_year=NULL, end_year=NULL) {
  # Do not cache an HTML error response as an empty list.
  list_file <- function(url, name, pattern) {
    .refreshed_file(url, file.path(cache_dir, name), function(path)
      isTRUE(grepl(pattern, readLines(path, n = 1L, warn = FALSE))), httr::user_agent(GHCN_USER_AGENT))
  }
  path <- list_file(GHCN_STATIONS_URL, "ghcnd-stations.txt", "^\\S{11} +-?[0-9.]+ +-?[0-9.]+ ")
  ln <- readLines(path, warn = FALSE)
  ln <- ln[nchar(ln) >= 31]
  stations <- data.frame(
    sid = trimws(substr(ln, 1, 11)),
    lat = suppressWarnings(as.numeric(substr(ln, 13, 20))),
    lon = suppressWarnings(as.numeric(substr(ln, 22, 30))),
    stringsAsFactors = FALSE)
  stations <- stations[is.finite(stations$lat) & is.finite(stations$lon),]
  if (!is.null(start_year) && !is.null(end_year)) {
    inventory <- list_file(sub("stations", "inventory", GHCN_STATIONS_URL), "ghcnd-inventory.txt",
                           "^\\S{11} .{19}[A-Z]{3}[A-Z0-9] [0-9]{4} [0-9]{4}")
    eligible <- .ghcn_inventory_eligible(readLines(inventory,warn=FALSE),start_year,end_year)
    stations <- stations[stations$sid %in% eligible,]
  }
  stations
}

.ghcn_haversine <- function(lat0, lon0, lats, lons) {
  R <- 6371
  dlat <- (lats - lat0) * pi / 180
  dlon <- (lons - lon0) * pi / 180
  a <- sin(dlat / 2)^2 + cos(lat0 * pi / 180) * cos(lats * pi / 180) * sin(dlon / 2)^2
  2 * R * asin(pmin(1, sqrt(a)))
}

# Daily frame of one station, or NULL when it has no such days. The NCEI data service
# filters by station, period and element, in metric units: degC and mm (no /10).
#
# The answer is cached; one fetched before the period was settled is renewed once a day.
# An outage raises, so that a point never moves on to a farther station because of it.
.ghcn_fetch_station <- function(sid, start_year, end_year, cache_dir) {
  path <- file.path(cache_dir, sprintf("%s_%d_%d.csv", sid, start_year, end_year))
  settled <- as.Date(sprintf("%d-12-31", end_year)) + .weather_latency_days
  valid <- function(file) isTRUE(grepl("STATION", readLines(file, n = 1L, warn = FALSE)))
  if (!(file.exists(path) && valid(path) &&
        (.checked_today(path) || as.Date(file.mtime(path), tz = "") > settled))) {
    .download_file(GHCN_DATA_SERVICE, path, valid = valid, httr::user_agent(GHCN_USER_AGENT), query = list(
      dataset = "daily-summaries", stations = sid, startDate = sprintf("%d-01-01", start_year),
      endDate = sprintf("%d-12-31", end_year), dataTypes = "TMAX,TMIN,PRCP", units = "metric", format = "csv"))
  }
  df <- utils::read.csv(path, stringsAsFactors = FALSE)
  if (!all(c("DATE", "TMAX", "TMIN") %in% names(df)) || !nrow(df)) return(NULL)
  d <- as.Date(df$DATE)
  out <- data.frame(
    DATE = format(d, "%Y%j"), YEAR = as.integer(format(d, "%Y")), MM = as.integer(format(d, "%m")),
    SRAD = -99,
    TMAX = suppressWarnings(as.numeric(df$TMAX)),
    TMIN = suppressWarnings(as.numeric(df$TMIN)),
    RAIN = if ("PRCP" %in% names(df)) suppressWarnings(as.numeric(df$PRCP)) else -99,
    TDEW = -99, RH2M = -99, WIND = -99, stringsAsFactors = FALSE)
  out <- out[!is.na(out$TMAX) & !is.na(out$TMIN), ]
  if (nrow(out)) out
}

# For each point the nearest stations are tried in order until one has complete
# Tmax/Tmin/rain for the requested years; its distance is written to the file header. The
# run stops when NOAA cannot be reached. Mirrors weather_ghcn.py.
process_weather_ghcn <- function(shapefile, start_year, end_year, output_dir,
                                 id_col, lat_col, lon_col, n_cores, log_file,
                                 ghcn_cache_dir, max_candidates = 8, srad_method = "bristow_campbell") {
  if (!srad_method %in% c("bristow_campbell", "none")) stop("srad_method must be bristow_campbell or none")
  provider_prepare_output(output_dir, "process_weather_ghcn")
  period <- .published_period(start_year, end_year, 1)
  years <- as.integer(format(period, "%Y"))
  # A station has to report until the newest day that every provider has published.
  settled <- min(period[2], Sys.Date() - .weather_latency_days)
  stations <- .ghcn_load_stations(ghcn_cache_dir, years[1], max(years[1], as.integer(format(settled, "%Y"))))
  message(sprintf("--- Starting GHCN-Daily Processing (Years: %d-%d) ---", start_year, end_year))
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])

  write_point <- function(point) {
    tryCatch({
      for (k in seq_len(nrow(point$stations))) {
        station <- point$stations[k, ]
        frame <- .ghcn_fetch_station(station$sid, years[1], years[2], ghcn_cache_dir)
        if (is.null(frame)) next
        frame$SRAD <- 0
        trimmed <- .weather_trim_latency(frame, period[2])
        frame <- trimmed$data; frame$SRAD <- -99
        complete <- tryCatch({
          weather_validate_daily_forcing(frame, period[1], trimmed$end, allow_missing_srad = TRUE,
                                         allow_temperature_inversion = TRUE)
          TRUE
        }, error = function(e) FALSE)
        if (!complete) next
        if (srad_method == "bristow_campbell")
          frame$SRAD <- estimate_srad_bristow_campbell(frame$DATE, frame$TMAX, frame$TMIN, station$lat)
        if (station$km > 100)
          message(sprintf("WARNING: nearest complete GHCN station for point %s is %.0f km away (%s).",
                          point$id, station$km, station$sid))
        weather_write_wth(frame, point$id, point$lat, point$lon, output_dir,
                          sprintf("GHCN-Daily %s at %.0f km (SRAD: %s)", station$sid, station$km, srad_method), "GHCN",
                          allow_missing_srad = srad_method == "none", allow_temperature_inversion = TRUE)
        return(TRUE)
      }
      reason <- sprintf("no GHCN station with Tmax/Tmin near (%.3f,%.3f) in %d-%d",
                        point$lat, point$lon, start_year, end_year)
      record_provider_outcome(output_dir, point$id, "no_data", reason)
      stop(reason)
    }, error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      .log_point_failure(log_file, point$id, point$lat, point$lon, e)
      FALSE
    })
  }

  jobs <- lapply(seq_len(nrow(points)), function(k) {
    km <- .ghcn_haversine(points$lat[k], points$lon[k], stations$lat, stations$lon)
    nearest <- utils::head(order(km), max_candidates)
    c(as.list(points[k, ]), list(stations = cbind(stations[nearest, ], km = km[nearest])))
  })
  jobs <- jobs[order(vapply(jobs, function(job) c(job$stations$sid, "")[1], character(1)))]
  # Few parallel requests: NCEI limits the rate per address.
  written <- sum(unlist(.provider_map(jobs, write_point, min(as.integer(n_cores), 4L))))
  message(sprintf("\nGHCN-Daily processing complete: %d/%d point(s) written.\n", written, nrow(points)))
}
