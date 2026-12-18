PRISM_URL <- "https://services.nacse.org/prism/data/get/us/4km/%s/%s"
PRISM_VARS <- c(ppt = "RAIN", tmax = "TMAX", tmin = "TMIN", tdmean = "TDEW")
# Polite spacing between NACSE requests (seconds) to avoid throttle responses.
PRISM_REQUEST_DELAY <- 1.0

# ACIS Web Services GridData endpoint and PRISM grid code (grid 21)
ACIS_GRIDDATA_URL <- "https://data.rcc-acis.org/GridData"
ACIS_PRISM_GRID <- "21"

.prism_is_zip <- function(path) {
  # A valid zip starts with the magic bytes "PK" (0x50 0x4B). NACSE throttle
  # responses are small HTML/text bodies that fail this check.
  if (!file.exists(path) || file.info(path)$size < 4) return(FALSE)
  magic <- readBin(path, "raw", n = 2)
  identical(magic, as.raw(c(0x50, 0x4B)))
}

.prism_download_grid <- function(var, day, cache_dir) {
  ymd <- format(day, "%Y%m%d")
  out_dir <- file.path(cache_dir, var, ymd)
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  existing <- list.files(out_dir, pattern = "\\.(bil|tif|tiff)$", full.names = TRUE, ignore.case = TRUE)
  if (length(existing)) return(existing[1])
  zip_path <- file.path(out_dir, paste0(var, "_", ymd, ".zip"))
  ok <- tryCatch({
    Sys.sleep(PRISM_REQUEST_DELAY)
    utils::download.file(sprintf(PRISM_URL, var, ymd), zip_path, mode = "wb", quiet = TRUE)
    if (.prism_is_zip(zip_path)) {
      utils::unzip(zip_path, exdir = out_dir)
      TRUE
    } else {
      message(sprintf("  PRISM %s %s: response was not a valid zip (likely throttled); skipping.", var, ymd))
      FALSE
    }
  }, error = function(e) FALSE)
  if (!isTRUE(ok)) return(NA_character_)
  existing <- list.files(out_dir, pattern = "\\.(bil|tif|tiff)$", full.names = TRUE, ignore.case = TRUE)
  if (length(existing)) existing[1] else NA_character_
}

.prism_acis_request <- function(lat, lon, sdate, edate) {
  list(version = 3L, loc = sprintf("%.4f,%.4f", lon, lat), grid = ACIS_PRISM_GRID,
       sdate = sdate, edate = edate, elements = "maxt,mint,pcpn", units = "degreeC,degreeC,mm", precision = 2L)
}

.prism_acis_cache_file <- function(cache_dir, lat, lon, sdate, edate) {
  file.path(cache_dir, sprintf("prism_acis_v3_21_%.4f_%.4f_%s_%s.json", lon, lat, sdate, edate))
}

.prism_complete_acis_matrix <- function(mat, sdate, edate) {
  tryCatch({
    if (as.Date(sdate) > as.Date(edate)) return(FALSE)
    dates <- format(seq(as.Date(sdate), as.Date(edate), by = "day"), "%Y-%m-%d")
    if (!is.matrix(mat) || ncol(mat) != 4L || nrow(mat) != length(dates) ||
        !identical(as.character(mat[, 1]), dates)) return(FALSE)
    tmax <- suppressWarnings(as.numeric(mat[, 2]))
    tmin <- suppressWarnings(as.numeric(mat[, 3]))
    rain <- suppressWarnings(as.numeric(mat[, 4]))
    trace <- !is.na(mat[, 4]) & tolower(trimws(as.character(mat[, 4]))) == "t"
    rain[trace] <- 0
    all(is.finite(tmax) & is.finite(tmin) & is.finite(rain) &
        tmin >= -90 & tmin <= 70 & tmax >= -90 & tmax <= 70 & rain >= 0 & rain <= 2000)
  }, error = function(e) FALSE)
}

.prism_publish_acis_wth <- function(df, pid, lat, lon, output_dir, source_label,
                                   sdate, edate, srad_method) {
  required <- c("TMAX", "TMIN", "RAIN", if (srad_method != "none") "SRAD")
  valid <- tryCatch({
    weather_validate_daily_forcing(df, sdate, edate, allow_missing_srad = srad_method == "none", allow_temperature_inversion = TRUE)
    TRUE
  }, error = function(e) FALSE)
  if (!valid) return(FALSE)
  stage <- tempfile(".prism-", tmpdir = output_dir)
  dir.create(stage)
  on.exit(unlink(stage, recursive = TRUE), add = TRUE)
  written <- tryCatch({
    weather_write_wth(df, pid, lat, lon, stage, source_label, "PRSM", wndht = -99,
                      allow_missing_srad = srad_method == "none", allow_temperature_inversion = TRUE)
    TRUE
  }, error = function(e) FALSE)
  if (!written) return(FALSE)
  path <- file.path(stage, paste0(pid, ".WTH"))
  if (!is_wth_valid(path, start_date = sdate, end_date = edate,
                    required_columns = required, allow_temperature_inversion = TRUE)) return(FALSE)
  if (!file.rename(path, file.path(output_dir, paste0(pid, ".WTH")))) {
    stop("Failed to atomically publish PRISM weather file")
  }
  TRUE
}

.prism_all_missing_acis_matrix <- function(mat, sdate, edate) {
  dates <- format(seq(as.Date(sdate), as.Date(edate), by = "day"), "%Y-%m-%d")
  is.matrix(mat) && ncol(mat) == 4L && nrow(mat) == length(dates) &&
    length(dates) > 0L && identical(as.character(mat[, 1]), dates) &&
    all(toupper(trimws(as.character(mat[, 2:4]))) %in% c("-999", "-999.0", "M"))
}

.prism_fetch_acis_point <- function(lat, lon, sdate, edate, cache_file = NULL, max_retries = 3) {
  request <- .prism_acis_request(lat, lon, sdate, edate)
  if (!is.null(cache_file) && file.exists(cache_file)) {
    content_text <- paste(readLines(cache_file, warn = FALSE), collapse = "\n")
    parsed <- tryCatch(jsonlite::fromJSON(content_text), error = function(e) NULL)
    if (is.list(parsed) && identical(parsed$request, request) &&
        .prism_complete_acis_matrix(parsed$data, sdate, edate)) {
      return(parsed$data)
    }
  }

  payload <- list(
    loc = sprintf("%.4f,%.4f", lon, lat),
    sdate = sdate,
    edate = edate,
    grid = ACIS_PRISM_GRID,
    elems = list(
      list(name = "maxt", units = "degreeC", prec = 2L),
      list(name = "mint", units = "degreeC", prec = 2L),
      list(name = "pcpn", units = "mm", prec = 2L)
    )
  )

  attempt <- 1
  body_json <- jsonlite::toJSON(payload, auto_unbox = TRUE)
  while (attempt <= max_retries) {
    res <- tryCatch({
      httr::POST(
        url = ACIS_GRIDDATA_URL,
        body = body_json,
        httr::content_type_json(),
        httr::timeout(60)
      )
    }, error = function(e) NULL)

    if (!is.null(res) && httr::status_code(res) == 200) {
      txt <- httr::content(res, "text", encoding = "UTF-8")
      if (nzchar(trimws(txt))) {
        parsed <- tryCatch(jsonlite::fromJSON(txt), error = function(e) NULL)
        if (is.list(parsed) && .prism_all_missing_acis_matrix(parsed$data, sdate, edate)) {
          return(parsed$data) # Evidence only: never cache or publish missing forcing.
        }
        if (is.list(parsed) && .prism_complete_acis_matrix(parsed$data, sdate, edate)) {
          if (!is.null(cache_file)) {
            dir.create(dirname(cache_file), recursive = TRUE, showWarnings = FALSE)
            stage <- tempfile(".prism-", tmpdir = dirname(cache_file), fileext = ".json")
            tryCatch({
              writeLines(jsonlite::toJSON(list(request = request, data = parsed$data),
                                         auto_unbox = TRUE, digits = NA), stage)
              if (.Platform$OS.type == "windows" && file.exists(cache_file)) unlink(cache_file)
              if (!file.rename(stage, cache_file)) stop("Failed to atomically publish PRISM cache")
            }, finally = unlink(stage))
          }
          return(parsed$data)
        }
      }
    }
    if (attempt < max_retries) Sys.sleep(1.0 * attempt)
    attempt <- attempt + 1
  }
  return(NULL)
}

.prism_parse_acis_matrix <- function(mat, lat, srad_method = "bristow_campbell") {
  if (is.null(mat) || !is.matrix(mat) || nrow(mat) == 0 || ncol(mat) < 4) {
    return(NULL)
  }
  dates_raw <- as.character(mat[, 1])
  d <- as.Date(dates_raw)
  valid_dates <- !is.na(d)
  if (!any(valid_dates)) return(NULL)

  dates_raw <- dates_raw[valid_dates]
  d <- d[valid_dates]
  tmax_raw <- mat[valid_dates, 2]
  tmin_raw <- mat[valid_dates, 3]
  rain_raw <- mat[valid_dates, 4]

  tmax <- suppressWarnings(as.numeric(tmax_raw))
  tmin <- suppressWarnings(as.numeric(tmin_raw))
  rain <- suppressWarnings(as.numeric(rain_raw))

  # ACIS trace precipitation marker "T" or "t" -> 0 mm
  trace_mask <- !is.na(rain_raw) & tolower(trimws(as.character(rain_raw))) == "t"
  rain[trace_mask] <- 0.0

  # ACIS missing / sentinel handling
  tmax[!is.finite(tmax) | tmax == -999] <- NA
  tmin[!is.finite(tmin) | tmin == -999] <- NA
  rain[!is.finite(rain) | rain == -999] <- NA

  valid_rows <- !is.na(tmax) & !is.na(tmin)
  if (!any(valid_rows)) return(NULL)

  d <- d[valid_rows]
  tmax <- tmax[valid_rows]
  tmin <- tmin[valid_rows]
  rain <- rain[valid_rows]

  DATE <- sprintf("%d%03d", as.integer(format(d, "%Y")), as.integer(format(d, "%j")))
  YEAR <- as.integer(format(d, "%Y"))
  MM   <- as.integer(format(d, "%m"))

  if (srad_method == "bristow_campbell") {
    SRAD <- estimate_srad_bristow_campbell(DATE, tmax, tmin, lat)
  } else {
    SRAD <- rep(-99, length(DATE))
  }

  data.frame(
    DATE = DATE,
    YEAR = YEAR,
    MM   = MM,
    SRAD = SRAD,
    TMAX = tmax,
    TMIN = tmin,
    RAIN = ifelse(is.na(rain), -99, rain),
    TDEW = rep(-99, length(DATE)),
    RH2M = rep(-99, length(DATE)),
    WIND = rep(-99, length(DATE)),
    stringsAsFactors = FALSE
  )
}

process_weather_prism <- function(shapefile, start_year, end_year, output_dir,
                                  id_col, lat_col, lon_col, n_cores, log_file,
                                  prism_cache_dir = NULL, srad_method = "bristow_campbell",
                                  backend = "acis", point_chunk_size = 32) {
  provider_prepare_output(output_dir, "process_weather_prism")
  backend_norm <- tolower(trimws(as.character(if (is.null(backend) || !length(backend)) "acis" else backend)[[1]]))
  if (!backend_norm %in% c("acis", "point", "nacse", "grid")) {
    stop(sprintf("Unknown PRISM backend: '%s'. Expected 'acis' or 'nacse'.", backend))
  }
  if (backend_norm %in% c("nacse", "grid") && (is.null(prism_cache_dir) || !nzchar(prism_cache_dir))) {
    stop("prism_cache_dir is required for the NACSE grid backend")
  }
  if (!srad_method %in% c("bristow_campbell", "none", "prism")) {
    stop(sprintf("Unknown srad_method: '%s'. Expected 'bristow_campbell', 'prism' or 'none'.", srad_method))
  }
  if (srad_method == "prism" && (is.null(prism_cache_dir) || !nzchar(prism_cache_dir))) stop("prism_cache_dir is required for native soltotal grids")
  if (!is.finite(point_chunk_size) || point_chunk_size < 1) stop("point_chunk_size must be positive")
  if (start_year < 1981) stop("PRISM daily data starts in 1981")
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  if (!is.null(prism_cache_dir) && nzchar(as.character(prism_cache_dir))) {
    dir.create(prism_cache_dir, recursive = TRUE, showWarnings = FALSE)
  }

  coords <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords$ids
  lats <- coords$lats
  lons <- coords$lons

  source_label <- if (srad_method == "bristow_campbell") {
    "PRISM 4km (SRAD estimated: Bristow-Campbell 1984)"
  } else {
    if (srad_method == "prism") "PRISM 4km (SRAD: native soltotal)" else "PRISM 4km (SRAD unavailable)"
  }

  if (backend_norm %in% c("acis", "point")) {
    message(sprintf("--- Starting PRISM ACIS Point Processing (Years: %d-%d) ---", start_year, end_year))
    if (srad_method == "bristow_campbell") {
      message("  PRISM: Estimating solar radiation using Bristow-Campbell (1984)")
    } else if (srad_method == "prism") {
      message("  PRISM: Fetching native soltotal solar grids (MJ/m2/day)")
    } else {
      message("  PRISM: Solar radiation estimation disabled (srad_method='none')")
    }

    sdate <- sprintf("%04d-01-01", as.integer(start_year))
    latest_safe <- Sys.Date() - 2
    edate <- format(min(as.Date(sprintf("%04d-12-31", as.integer(end_year))), latest_safe), "%Y-%m-%d")
    if (sdate > edate) stop("PRISM start date is after the available end date")

    cache_dir <- if (!is.null(prism_cache_dir) && nzchar(as.character(prism_cache_dir))) {
      file.path(prism_cache_dir, "acis")
    } else {
      NULL
    }
    if (!is.null(cache_dir)) dir.create(cache_dir, recursive = TRUE, showWarnings = FALSE)

    written <- 0
    for (i in seq_along(ids)) {
      pid <- ids[i]
      lat <- lats[i]
      lon <- lons[i]
      cache_file <- if (!is.null(cache_dir)) {
        .prism_acis_cache_file(cache_dir, lat, lon, sdate, edate)
      } else {
        NULL
      }
      mat <- .prism_fetch_acis_point(lat, lon, sdate, edate, cache_file)
      if (!.prism_complete_acis_matrix(mat, sdate, edate)) {
        no_data <- .prism_all_missing_acis_matrix(mat, sdate, edate)
        record_provider_outcome(output_dir, pid, if (no_data) "no_data" else "retryable",
          if (no_data) "ACIS returned a full all-missing history" else
            "ACIS transport or incomplete/invalid response; retry at the original coordinate")
        write(sprintf("PRISM point %s: incomplete or invalid ACIS history for %s through %s; not published",
                      pid, sdate, edate), file = log_file, append = TRUE)
        next
      }
      df <- .prism_parse_acis_matrix(mat, lat, srad_method)
      if (srad_method == "prism") {
        solar_dates <- seq(as.Date(sdate), as.Date(edate), by = "day")
        pv <- terra::vect(data.frame(lon = lon, lat = lat), geom = c("lon", "lat"), crs = "EPSG:4326")
        df$SRAD <- vapply(seq_along(solar_dates), function(di) {
          p <- .prism_download_grid("soltotal", solar_dates[di], prism_cache_dir)
          if (is.na(p)) NA_real_ else as.numeric(terra::extract(terra::rast(p), pv, ID = FALSE)[1, 1])
        }, numeric(1))
      }
      if (is.null(df) || nrow(df) == 0) {
        write(sprintf("PRISM point %s: no valid TMAX/TMIN data extracted", pid), file = log_file, append = TRUE)
        next
      }
      if (.prism_publish_acis_wth(df, pid, lat, lon, output_dir, source_label, sdate, edate, srad_method)) {
        written <- written + 1
      } else {
        write(sprintf("PRISM point %s: invalid WTH forcing; not published", pid), file = log_file, append = TRUE)
      }
    }
    message(sprintf("\nPRISM processing complete: %d/%d point(s) written.\n", written, length(ids)))
    return(invisible(written))
  }

  # Legacy NACSE CONUS grid download / raster extraction backend
  if (!requireNamespace("terra", quietly = TRUE)) stop("package 'terra' required for PRISM grid backend")
  dates <- seq(as.Date(sprintf("%d-01-01", start_year)),
               min(as.Date(sprintf("%d-12-31", end_year)), Sys.Date() - 2),
               by = "day")
  pts <- sf::st_transform(shapefile, 4326)
  pts_vect <- terra::vect(pts)
  written <- 0
  variables <- PRISM_VARS
  if (srad_method == "prism") variables <- c(variables, soltotal = "SRAD")
  for (offset in seq(1, length(ids), by = as.integer(point_chunk_size))) {
    indices <- offset:min(length(ids), offset + as.integer(point_chunk_size) - 1)
    request <- list(schema = 1L, dates = as.character(c(dates[1], tail(dates,1))), lats = lats[indices], lons = lons[indices], variables = variables)
    key_file <- tempfile(); saveRDS(request, key_file, version = 2)
    key <- unname(tools::md5sum(key_file)); unlink(key_file)
    extraction_dir <- file.path(prism_cache_dir, "point-extractions", "R")
    dir.create(extraction_dir, recursive = TRUE, showWarnings = FALSE)
    extracted <- file.path(extraction_dir, paste0(key, ".rds"))
    cached <- if (file.exists(extracted)) tryCatch(readRDS(extracted), error = function(e) NULL) else NULL
    required <- c("TMAX", "TMIN", "RAIN", if (srad_method == "prism") "SRAD")
    arrays <- if (is.list(cached) && identical(cached$request, request)) cached$arrays else NULL
    if (!is.null(arrays) && any(vapply(arrays, function(a) !identical(dim(a), c(length(dates), length(indices))), logical(1)))) arrays <- NULL
    if (!is.null(arrays) && (!all(required %in% names(arrays)) || any(vapply(arrays[required], function(a) any(!is.finite(a)), logical(1))))) arrays <- NULL
    if (is.null(arrays)) {
      arrays <- setNames(lapply(variables, function(v) matrix(NA_real_, length(dates), length(indices))), variables)
      for (di in seq_along(dates)) {
        for (var in names(variables)) {
          p <- .prism_download_grid(var, dates[di], prism_cache_dir)
          if (!is.na(p)) arrays[[variables[[var]]]][di, ] <- as.numeric(terra::extract(terra::rast(p), pts_vect[indices], ID = FALSE)[, 1])
        }
      }
      if (all(vapply(arrays[required], function(a) all(is.finite(a)), logical(1)))) {
        stage <- tempfile(".extract-", tmpdir = extraction_dir)
        saveRDS(list(request = request, arrays = arrays), stage, version = 2)
        if (!file.rename(stage, extracted)) {unlink(stage); stop("Cannot publish point extraction cache")}
      }
    }
    for (j in seq_along(indices)) {
      i <- indices[j]
      df <- as.data.frame(lapply(arrays, function(x) x[, j]))
      df$DATE <- format(dates, "%Y%j"); df$YEAR <- as.integer(format(dates, "%Y")); df$MM <- as.integer(format(dates, "%m"))
      df$RH2M <- -99; df$WIND <- -99
      if (srad_method == "bristow_campbell") df$SRAD <- estimate_srad_bristow_campbell(df$DATE, df$TMAX, df$TMIN, lats[i])
      if (srad_method == "none") df$SRAD <- -99
      if (.prism_publish_acis_wth(df, ids[i], lats[i], lons[i], output_dir, source_label, as.character(dates[1]), as.character(tail(dates, 1)), srad_method)) written <- written + 1
      else write(sprintf("PRISM point %s: incomplete or invalid raster forcing; not published", ids[i]), log_file, append = TRUE)
    }
  }
  message(sprintf("PRISM processing complete: %d/%d point(s) written.", written, length(ids)))
  invisible(written)
}
