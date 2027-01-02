# Internal helpers for local/cache-backed gridded weather sources.

weather_calc_tav <- function(df) .wth_tav_amp(df$YEAR, df$MM, (df$TMAX + df$TMIN) / 2)[["tav"]]

weather_calc_amp <- function(df) .wth_tav_amp(df$YEAR, df$MM, (df$TMAX + df$TMIN) / 2)[["amp"]]

weather_tdew_from_rh <- function(tmean_c, rh_pct) {
  rh <- pmin(pmax(rh_pct, 1), 100)
  rh[!is.finite(rh_pct) | rh_pct < 0 | rh_pct > 100] <- NA_real_
  a <- 17.625; b <- 243.04
  gamma <- log(rh / 100) + (a * tmean_c) / (b + tmean_c)
  (b * gamma) / (a - gamma)
}

weather_convert_units <- function(vals, units, kind, wind_height_m = NULL) {
  vals[!is.finite(vals) | vals %in% c(-99, -999, -9999)] <- NA_real_
  u <- gsub("per", "/", gsub("[[:space:]_^*]", "", tolower(if (is.null(units)) "" else units)), fixed = TRUE)
  unsupported <- function() stop(sprintf("Unsupported or missing %s units: %s", kind, units))
  if (kind == "temp") {
    if (u %in% c("k", "kelvin", "degk", "degreek", "degreeskelvin")) return(vals - 273.15)
    if (u %in% c("c", "degc", "celsius", "degreecelsius", "degreescelsius", "°c")) return(vals)
    unsupported()
  }
  if (kind == "rain") {
    if (u %in% c("mm", "mm/day", "mmday-1", "mmd-1", "kgm-2", "kg/m2")) return(vals)
    if (u %in% c("kgm-2s-1", "kg/m2/s", "mms-1", "mm/s")) return(vals * 86400)
    if (u %in% c("m", "m/day", "mday-1")) return(vals * 1000)
    unsupported()
  }
  if (kind == "srad") {
    if (u %in% c("wm-2", "w/m2")) return(vals * 0.0864)
    for (prefix in c("mj", "kj", "j")) {
      if (u %in% paste0(prefix, c("m-2", "/m2", "m-2day-1", "m-2d-1", "/m2/day", "m-2/day"))) {
        return(vals * c(mj = 1, kj = .001, j = 1e-6)[[prefix]])
      }
    }
    unsupported()
  }
  if (kind == "wind") {
    if (u %in% c("km/h", "kmh-1")) vals <- vals / 3.6
    else if (!u %in% c("m/s", "ms-1")) unsupported()
    if (is.null(wind_height_m) || !is.finite(wind_height_m) || wind_height_m < .1) stop("Wind requires an explicit height_m in metres")
    if (wind_height_m == 2) return(vals)
    return(vals * log(67.8 * 2 - 5.42) / log(67.8 * wind_height_m - 5.42))
  }
  if (kind == "vp") {
    if (u == "pa") vals <- vals / 100
    else if (u == "kpa") vals <- vals * 10
    else if (!u %in% c("hpa", "mbar")) unsupported()
    vals[vals <= 0] <- NA_real_
    ln <- log(vals / 6.1094)
    return(243.04 * ln / (17.625 - ln))
  }
  if (kind %in% c("rh", "rh2m")) {
    if (u %in% c("1", "fraction")) return(vals * 100)
    if (u %in% c("%", "percent", "percentage")) return(vals)
    unsupported()
  }
  vals
}

weather_write_wth <- function(df, pid, lat, lon, output_dir, source_label,
                              insi, refht = 2.0, wndht = 2.0, allow_missing_srad = FALSE,
                              allow_temperature_inversion = FALSE,
                              title = sprintf("%s (Point ID: %s)", source_label, pid)) {
  df <- weather_validate_daily_forcing(df, allow_missing_srad = allow_missing_srad,
                                       allow_temperature_inversion = allow_temperature_inversion)
  tav <- weather_calc_tav(df); amp <- weather_calc_amp(df)
  header <- sprintf(
    "$WEATHER DATA: %s\n%s\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    title, .format_wth_station(insi, lat, lon, NULL, tav, amp, refht, wndht))
  d <- df
  for (nm in c("SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")) d[[nm]][is.na(d[[nm]])] <- -99
  tmax <- .format_wth_value(d$TMAX)
  tmin <- .format_wth_value(d$TMIN)
  if (insi == "PRSM") {
    near <- which(as.numeric(tmax) == 0 & as.numeric(tmin) == 0)
    inverted <- near[d$TMAX[near] < d$TMIN[near]]
    if (length(inverted)) stop("Inverted near-zero PRISM temperatures on ", d$DATE[inverted[1]])
    tmax[near] <- .format_wth_value(d$TMAX[near], 2L)
    tmin[near] <- .format_wth_value(d$TMIN[near], 2L)
    adjust <- near[as.numeric(tmax[near]) == 0 & as.numeric(tmin[near]) == 0]
    if (length(adjust)) {
      tmax[adjust] <- .format_wth_value(0.1)
      warning("PRISM ", pid, ": DSSAT zero-pair adjustment, TMAX=0.1 C on ",
              paste(d$DATE[adjust], collapse = ", "), call. = FALSE)
    }
  }
  lines <- sprintf("%7s%s%s%s%s%s%s%s",
                   d$DATE, .format_wth_value(d$SRAD), tmax, tmin, .format_wth_value(d$RAIN), .format_wth_value(d$TDEW), .format_wth_value(d$RH2M), .format_wth_value(.weather_wind_run(d$WIND)))
  lines <- gsub("-99.0", "  -99", lines, fixed = TRUE)
  dest <- file.path(output_dir, sprintf("%s.WTH", pid))
  stage <- tempfile(pattern = paste0(".", pid), tmpdir = output_dir)
  on.exit(unlink(stage), add = TRUE)
  writeLines(c(header, lines), stage)
  if (!file.rename(stage, dest)) stop("Weather publication failed")
}

weather_find_nc_files <- function(nc_dir, tokens) {
  if (!nzchar(nc_dir) || !dir.exists(nc_dir)) return(character())
  files <- list.files(nc_dir, pattern = "\\.nc$", full.names = TRUE, recursive = TRUE)
  stems <- tolower(tools::file_path_sans_ext(basename(files)))
  tokens <- gsub("^[_.-]+|[_.-]+$", "", tolower(tokens))
  hit <- vapply(stems, function(stem) any(vapply(tokens, function(t) {
    pattern <- paste0("(^|[^a-z0-9])", gsub("[^a-z0-9]+", "[^a-z0-9]+", t), "($|[^a-z0-9])")
    grepl(pattern, stem)
  }, logical(1))), logical(1))
  files[hit]
}

weather_find_nc_file <- function(nc_dir, tokens) {
  files <- weather_find_nc_files(nc_dir, tokens)
  if (length(files)) files[1] else NA_character_
}

# Daily values of each point, named by DATE code. A point outside the grid gets none;
# only when every point is outside does this stop.
weather_extract_netcdf_series <- function(path, ids, pts_vect, start_year, end_year, kind, wind_height_m = NULL) {
  if (!requireNamespace("terra", quietly = TRUE)) stop("package 'terra' required for gridded NetCDF weather")
  r <- terra::rast(path)
  if (!terra::is.lonlat(r) || !terra::is.lonlat(pts_vect)) stop("Weather coordinates must be geographic longitude/latitude")
  timestamps <- terra::time(r)
  tt <- as.Date(timestamps)
  if (all(is.na(tt))) tt <- as.Date(terra::time(r), origin = "1970-01-01")
  yr <- as.integer(format(tt, "%Y"))
  keep <- which(yr >= start_year & yr <= end_year)
  if (!length(keep)) return(setNames(vector("list", length(ids)), ids))
  if (anyDuplicated(timestamps[keep])) {
    stop("Duplicate weather timestamps; remove overlapping records before extraction")
  }
  if (anyDuplicated(tt[keep])) {
    stop("Subdaily weather data is unsupported; provide one daily record per date")
  }
  r <- r[[keep]]; tt <- tt[keep]
  declared <- tryCatch(terra::units(r), error = function(e) "")
  if (length(unique(declared)) > 1) stop("Weather chunks have inconsistent units")
  units <- declared[1]
  if (kind == "wind" && is.null(wind_height_m)) {
    nc <- ncdf4::nc_open(path[1]); on.exit(ncdf4::nc_close(nc), add = TRUE)
    vars <- names(nc$var)
    heights <- lapply(vars, function(v) ncdf4::ncatt_get(nc, v, "height_m"))
    valid <- vapply(heights, function(x) isTRUE(x$hasatt), logical(1))
    if (sum(valid) == 1) wind_height_m <- as.numeric(heights[[which(valid)]]$value)
  }
  e <- terra::ext(r)
  res <- terra::res(r)
  crds <- terra::crds(pts_vect)
  outside <- rep(FALSE, length(ids))
  has_finite_ext <- all(is.finite(c(e$xmin, e$xmax, e$ymin, e$ymax))) && all(is.finite(res))
  if (has_finite_ext) {
    if (e$xmin >= 0) {
      crds[, 1] <- ifelse(crds[, 1] < 0, crds[, 1] + 360, crds[, 1])
    } else if (e$xmax <= 180) {
      crds[, 1] <- ifelse(crds[, 1] > 180, crds[, 1] - 360, crds[, 1])
    }
    bounds <- c(e$xmin + res[1]/2, e$xmax - res[1]/2, e$ymin + res[2]/2, e$ymax - res[2]/2)
    outside <- crds[, 2] < bounds[3] | crds[, 2] > bounds[4] | crds[, 1] < bounds[1] | crds[, 1] > bounds[2]
    for (i in which(outside)) {
      text <- sprintf("Point %s (%.4f, %.4f) is outside grid domain: lat [%.4f, %.4f], lon [%.4f, %.4f]",
                      ids[i], crds[i, 2], crds[i, 1], e$ymin, e$ymax, e$xmin, e$xmax)
      if (all(outside)) stop(text)
      message(text)
    }
  }
  pts_vect <- terra::vect(crds, crs = terra::crs(pts_vect))
  ex <- terra::extract(r, pts_vect, ID = FALSE)
  codes <- sprintf("%d%03d", as.integer(format(tt, "%Y")), as.integer(format(tt, "%j")))
  out <- setNames(vector("list", length(ids)), ids)
  for (i in seq_along(ids)) {
    vals <- weather_convert_units(as.numeric(ex[i, ]), units, kind, wind_height_m)
    good <- is.finite(vals) & !outside[i]
    v <- vals[good]; names(v) <- codes[good]
    out[[ids[i]]] <- v
  }
  out
}

process_local_netcdf_weather <- function(shapefile, start_year, end_year, output_dir,
                                         id_col, lat_col, lon_col, log_file,
                                         nc_dir, var_specs, source_label, insi,
                                         refht = 2.0, wndht = 2.0, srad_method = NULL) {
  if (!nzchar(nc_dir) || !dir.exists(nc_dir)) stop(sprintf("%s needs local NetCDF directory: %s", source_label, nc_dir))
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  pts <- sf::st_transform(shapefile, 4326)
  ids <- as.character(sf::st_drop_geometry(pts)[[id_col]])
  xy <- sf::st_coordinates(pts)
  lats <- xy[, 2]; lons <- xy[, 1]
  pts_vect <- terra::vect(pts)
  per_var <- list()
  for (v in names(var_specs)) {
    spec <- var_specs[[v]]
    paths <- weather_find_nc_files(nc_dir, spec$tokens)
    if (!length(paths)) {
      if (isTRUE(spec$required)) stop(sprintf("%s required variable %s not found in %s", source_label, v, nc_dir))
      message(sprintf("  %s: no NetCDF for %s; writing -99 where needed.", source_label, v))
      next
    }
    per_var[[v]] <- weather_extract_netcdf_series(paths, ids, pts_vect, start_year, end_year, spec$kind, wind_height_m = spec$height_m)
  }
  if (is.null(per_var$SRAD) && identical(srad_method, "bristow_campbell")) {
    per_var$SRAD <- setNames(vector("list", length(ids)), ids)
    for (i in seq_along(ids)) {
      codes <- names(per_var$TMAX[[ids[i]]])
      vals <- estimate_srad_bristow_campbell(codes, per_var$TMAX[[ids[i]]], per_var$TMIN[[ids[i]]][codes], lats[i])
      names(vals) <- codes; per_var$SRAD[[ids[i]]] <- vals
    }
    source_label <- paste0(source_label, " (SRAD estimated: Bristow-Campbell 1984)")
  }
  missing_forcing <- setdiff(c("TMAX", "TMIN", "RAIN", "SRAD"), names(per_var))
  if (length(missing_forcing)) {
    stop(sprintf("%s requires %s; refusing to write WTH with missing forcing",
                 source_label, paste(missing_forcing, collapse = ", ")), call. = FALSE)
  }
  written <- 0
  expected_end <- .last_local_day(per_var, end_year)
  for (k in seq_along(ids)) {
    pid <- ids[k]; lat <- lats[k]; lon <- lons[k]
    tryCatch({
      tmax <- per_var[["TMAX"]][[pid]]
      tmin <- per_var[["TMIN"]][[pid]]
      if (!length(tmax) || !length(tmin)) {
        record_provider_outcome(output_dir, pid, "no_data", sprintf("No %s data at this point", source_label))
        stop("No required TMAX/TMIN series extracted.")
      }
      dates <- names(tmax)
      expected <- format(seq(as.Date(sprintf("%d-01-01", start_year)), expected_end, by = "day"), "%Y%j")
      for (required in c("TMAX", "TMIN", "RAIN", "SRAD")) {
        actual <- names(per_var[[required]][[pid]])
        missing <- setdiff(expected, actual)
        if (length(missing)) stop(sprintf("%s incomplete (%d missing day(s))", required, length(missing)))
      }
      grab <- function(v) { s <- per_var[[v]][[pid]]; if (is.null(s)) rep(NA_real_, length(dates)) else as.numeric(s[dates]) }
      df <- data.frame(DATE = dates, YEAR = as.integer(substr(dates, 1, 4)),
                       MM = as.integer(format(as.Date(dates, "%Y%j"), "%m")),
                       TMAX = as.numeric(tmax), TMIN = grab("TMIN"),
                       RAIN = grab("RAIN"), SRAD = grab("SRAD"),
                       TDEW = grab("TDEW"), RH2M = grab("RH2M"), WIND = grab("WIND"))
      if (any(is.na(df$TDEW)) && !is.null(per_var[["TMEAN"]]) && !is.null(per_var[["RH2M"]]))
        df$TDEW[is.na(df$TDEW)] <- weather_tdew_from_rh(grab("TMEAN"), df$RH2M)[is.na(df$TDEW)]
      df <- df[!is.na(df$TMAX) & !is.na(df$TMIN), ]
      weather_write_wth(df, pid, lat, lon, output_dir, source_label, insi, refht, wndht,
                        allow_temperature_inversion = TRUE)
      written <- written + 1
    }, error = function(e) {
      msg <- sprintf("\n--- ERROR ---\n%s point %s (%.3f,%.3f): %s\n", source_label, pid, lat, lon, conditionMessage(e))
      cat(msg); write(msg, file = log_file, append = TRUE)
    })
  }
  written
}

weather_validate_daily_forcing <- function(df, start = NULL, end = NULL, allow_missing_srad = FALSE,
                                           allow_temperature_inversion = FALSE) {
  if (!nrow(df)) stop("Empty weather history")
  for (column in intersect(c("TMAX", "TMIN", "RAIN", "SRAD", "TDEW", "RH2M", "WIND", "YEAR", "MM"), names(df))) {
    df[[column]] <- suppressWarnings(as.numeric(as.character(df[[column]])))
    df[[column]][df[[column]] %in% c(-999, -9999)] <- NA_real_
  }
  df$DATE <- as.character(df$DATE)
  codes <- as.character(df$DATE)
  times <- as.Date(codes, "%Y%j")
  if (anyNA(times) || !identical(format(times, "%Y%j"), codes)) stop("Invalid weather date code")
  if (is.null(start)) start <- times[1]
  if (is.null(end)) end <- tail(times, 1)
  expected <- seq(as.Date(start), as.Date(end), by = "day")
  if (length(times) != length(expected) || any(times != expected)) stop("Weather calendar is incomplete, duplicated or unordered")
  core <- c("TMAX", "TMIN", "RAIN", if (!allow_missing_srad) "SRAD")
  values <- as.matrix(df[, core, drop = FALSE])
  if (any(!is.finite(values)) || any(values == -99)) stop("Missing core weather forcing")
  if ((!isTRUE(allow_temperature_inversion) && any(df$TMAX < df$TMIN)) ||
      any(df$TMIN < -90) || any(df$TMAX > 70) ||
      any(df$RAIN < 0) || (!allow_missing_srad && any(df$SRAD < 0))) stop("Invalid core weather forcing")
  invisible(df)
}

# First and last day to request, capped at the newest day a provider can have.
.published_period <- function(start_year, end_year, latency_days) {
  start <- as.Date(sprintf("%d-01-01", as.integer(start_year)))
  requested <- as.Date(sprintf("%d-12-31", as.integer(end_year)))
  end <- min(requested, Sys.Date() - latency_days)
  if (end < start) stop("No daily weather is published yet for ", start_year)
  if (end < requested) message(sprintf("NOTICE: requesting data up to %s; later days are not published yet.", end))
  c(start, end)
}

# Last day required from local files: 31 December, or earlier if not published yet.
# Trailing days may be missing from every point only within the latency window; anything
# older is a gap in the local files and rejects the point.
.last_local_day <- function(per_var, end_year, variables = c("TMAX", "TMIN", "RAIN", "SRAD")) {
  end <- min(as.Date(sprintf("%d-12-31", as.integer(end_year))), Sys.Date())
  newest <- lapply(per_var[variables], function(points) unlist(lapply(points, function(x) max(names(x), ""))))
  newest <- vapply(newest, function(x) max(as.character(x), ""), character(1))
  if (any(newest == "")) return(end)
  last <- as.Date(min(newest), "%Y%j")
  if (last < Sys.Date() - .weather_latency_days || last >= end) return(end)
  message(sprintf("NOTICE: the local files end on %s; later days are not published yet.", last))
  last
}

# Drop trailing days a provider has not published yet: list(data, end). They may be
# missing core values or absent. Gaps that are older or not at the end stay, so
# validation still rejects them. Mirrors weather_gridded_common.py:trim_latency_days.
.weather_latency_days <- 60L
.weather_trim_latency <- function(df, end) {
  end <- as.Date(end); recent <- Sys.Date() - .weather_latency_days
  if (end <= recent || !nrow(df)) return(list(data = df, end = end))
  core <- vapply(c("TMAX", "TMIN", "RAIN", "SRAD"), function(column) {
    x <- suppressWarnings(as.numeric(as.character(df[[column]])))
    is.finite(x) & !(x %in% c(-99, -999, -9999))
  }, logical(nrow(df)))
  complete <- rowSums(matrix(core, nrow = nrow(df))) == 4L
  times <- as.Date(as.character(df$DATE), "%Y%j")
  last_kept <- max(0L, which(complete | times <= recent))
  if (last_kept == 0L || times[last_kept] < recent || times[last_kept] >= end) return(list(data = df, end = end))
  message(sprintf("NOTICE: provider data end at %s; %d later day(s) are not published yet.",
                  times[last_kept], as.integer(end - times[last_kept])))
  list(data = df[seq_len(last_kept), , drop = FALSE], end = times[last_kept])
}

# Whether an existing .WTH is kept instead of downloading again. Only a readable
# file that starts on time but ends too early is refreshed (and one cut short by
# provider latency is reused for the rest of that day). Anything else may be the
# user's own and is never overwritten. Mirrors weather_file_current in Python.
.weather_file_current <- function(path, start, end) {
  if (!file.exists(path)) return(FALSE)
  start <- as.Date(start); end <- as.Date(end)
  valid <- function(...) is_wth_valid(path, start_date = start, ..., allow_temperature_inversion = TRUE)
  if (valid(end_date = end) || !valid()) return(TRUE)
  Sys.Date() - end < .weather_latency_days && as.Date(file.mtime(path), tz = "") == Sys.Date()
}

weather_atomic_write <- function(content, path) {
  stage <- tempfile(".weather-", tmpdir = dirname(path))
  on.exit(unlink(stage), add = TRUE)
  writeLines(content, stage)
  if (!file.rename(stage, path)) stop("Cannot atomically publish weather file")
}
