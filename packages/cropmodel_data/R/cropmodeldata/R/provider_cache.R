# Downloads into a shared cache. Mirrors provider_cache.py.

# Preparation does not enforce conversion provenance. Providers validate files.
provider_prepare_output <- function(output_dir, provider) {
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  if (!dir.exists(output_dir)) stop("Cannot create provider output directory: ", output_dir)
  invisible(NULL)
}

# Whether a cached file was downloaded, or compared with the server, today.
.checked_today <- function(path) {
  file.exists(path) && as.Date(file.mtime(path), tz = "") >= Sys.Date()
}

# The provider answered that it has no such file (HTTP 404 or 410).
.stop_file_missing <- function(...) {
  stop(structure(list(message = paste0(...), call = NULL),
                 class = c("dssat_file_missing", "error", "condition")))
}

# GET whose transport failures read as such: curl words them in many ways. Only
# certificate problems are permanent (see .provider_transient).
.http_get <- function(url, ...) {
  tryCatch(httr::GET(url, ...), error = function(e)
    stop("connection failed: ", conditionMessage(e), call. = FALSE))
}

# One GET with retries. Transport errors, 408, 429 and 5xx are transient and end in a
# dssat_connectivity_error; 404 and 410 in a dssat_file_missing. `read(response)` runs
# inside the retry, so a damaged answer is requested again. `...` goes to httr::GET.
.provider_get <- function(url, ..., read = identity, attempts = 4L, delay_seconds = 5,
                          stall_seconds = 120, total_seconds = 0, sleep = Sys.sleep) {
  .provider_retry(function() {
    response <- .http_get(url, ..., httr::config(
      connecttimeout = 30, low_speed_limit = 1, low_speed_time = stall_seconds,
      timeout_ms = total_seconds * 1000, accept_encoding = "identity"))
    status <- httr::status_code(response)
    if (status %in% c(404L, 410L)) .stop_file_missing("HTTP ", status, ": no such file: ", url)
    if (status %in% c(408L, 429L) || status >= 500L)
      stop("HTTP ", status, ": temporarily unavailable: ", url, call. = FALSE)
    if (status >= 400L) {
      error <- simpleError(paste0("HTTP ", status, ": ", url))
      error$http_status <- status
      stop(error)
    }
    read(response)
  }, attempts = attempts, delay_seconds = delay_seconds, sleep = sleep)
}

# Stream `url` to `dest`; a partial or unreadable file never takes its place.
#
# `valid(path)` checks the finished download before it is published. With `cached_ok`
# (`dest` is readable but may be outdated) the transfer is skipped when the server's copy
# has the same size and is not newer. `...` goes to httr::GET. Returns whether a new file
# was published.
.download_file <- function(url, dest, ..., valid = NULL, cached_ok = FALSE) {
  name <- basename(dest)
  dir.create(dirname(dest), recursive = TRUE, showWarnings = FALSE)
  # A hidden name, and the extension is kept: GDAL does not open a NetCDF-4 file without it.
  old <- Sys.glob(file.path(dirname(dest), paste0(".part-*-", name)))    # left by an interrupted run
  unlink(old[as.numeric(Sys.time()) - as.numeric(file.mtime(old)) > 86400])
  if (cached_ok && .same_as_server(url, dest)) {
    Sys.setFileTime(dest, Sys.time())
    return(invisible(FALSE))
  }
  stage <- tempfile(".part-", dirname(dest), paste0("-", name))
  on.exit(unlink(stage), add = TRUE)
  .provider_get(url, httr::write_disk(stage, overwrite = TRUE), ..., read = function(response) {
    size <- as.numeric(httr::headers(response)[["content-length"]])
    if (length(size) && file.size(stage) != size)
      stop("temporarily unavailable: ", name, " arrived incomplete", call. = FALSE)
    if (!is.null(valid) && !isTRUE(valid(stage)))
      stop("temporarily unavailable: ", name, " arrived unreadable", call. = FALSE)
    if (!file.rename(stage, dest)) stop("Cannot publish ", dest, call. = FALSE)
  })
  invisible(TRUE)
}

.same_as_server <- function(url, dest) {
  # A server that does not answer HEAD requests is asked for the whole file instead.
  tryCatch({
    response <- httr::HEAD(url, httr::timeout(60))
    headers <- httr::headers(response)
    size <- as.numeric(headers[["content-length"]])
    modified <- headers[["last-modified"]]
    httr::status_code(response) == 200L && length(size) == 1L && size == file.size(dest) &&
      (is.null(modified) || httr::parse_http_date(modified) <= file.mtime(dest))
  }, error = function(e) FALSE)
}

# Path of a provider file for the days `start` to `end`, fetched when needed.
#
# `last_day(path)` gives a file's newest day, or NA when it cannot be read. A cached file
# that ends before `end` is compared with the server once a day. Returns NULL when the
# provider has not published the period yet; an outage always raises, so a caller never
# mistakes it for missing data.
.period_file <- function(urls, dest, last_day, start, end, ...) {
  start <- as.Date(start); end <- as.Date(end)
  cached <- if (file.exists(dest)) last_day(dest) else as.Date(NA)
  if (!is.na(cached) && (cached >= end || .checked_today(dest))) return(dest)
  missing <- failure <- NULL
  for (url in urls) {
    problem <- tryCatch({
      .download_file(url, dest, valid = function(path) !is.na(last_day(path)),
                     cached_ok = !is.na(cached), ...)
      NULL
    }, error = function(e) e)
    if (is.null(problem)) return(dest)
    if (inherits(problem, "dssat_file_missing")) missing <- problem else failure <- problem
  }
  problem <- if (is.null(failure)) missing else failure
  if (!is.na(cached) && Sys.Date() - cached <= .weather_latency_days) {
    message(sprintf("  %s could not be refreshed (%s); using the cached copy, which ends on %s.",
                    basename(dest), conditionMessage(problem), cached))
    return(dest)
  }
  # Providers publish by month, so the first month decides whether a file is due.
  if (is.null(failure) && Sys.Date() - start <= 31L + .weather_latency_days) return(NULL)
  stop(problem)
}

# Path of a station list or index, compared with the server at most once a day. The
# cached copy stays in use when the server cannot be reached.
.refreshed_file <- function(url, dest, valid, ...) {
  cached <- file.exists(dest) && isTRUE(valid(dest))
  if (cached && .checked_today(dest)) return(dest)
  tryCatch(.download_file(url, dest, valid = valid, cached_ok = cached, ...), error = function(e) {
    if (!cached) stop(e)
    message(sprintf("  %s could not be refreshed (%s); using the cached copy.",
                    basename(dest), conditionMessage(e)))
  })
  dest
}

# Newest day of a daily NetCDF file with a readable first layer, or NA.
.netcdf_last_day <- function(path) {
  if (!file.exists(path) || file.size(path) == 0) return(as.Date(NA))
  tryCatch({
    r <- suppressWarnings(terra::rast(path))
    e <- terra::ext(r)
    invisible(terra::extract(r[[1]], matrix(c((e[1] + e[2]) / 2, (e[3] + e[4]) / 2), ncol = 2)))
    max(.netcdf_days(r))
  }, error = function(e) {
    message(sprintf("  Invalid/corrupt NetCDF %s: %s", basename(path), conditionMessage(e)))
    as.Date(NA)
  })
}

.netcdf_days <- function(r) {
  days <- as.Date(terra::time(r))
  # Some files carry the date only in the layer names.
  if (all(is.na(days))) days <- as.Date(gsub(".*?(\\d{4}\\.\\d{2}\\.\\d{2}).*", "\\1", names(r)), "%Y.%m.%d")
  days
}
