# Final AgERA5 download hardening.
#
# ecmwfr 2.x normalizes a target's extension to the extension of the returned
# CDS download URL.  Therefore targets such as `foo.zip.partial` and
# `foo.csv.partial` become `foo.zip.zip` / `foo.csv.csv`.  The canonical target
# must be requested directly.  These overrides are intentionally self-contained
# so `.agera5_download_job` also works when exported to a PSOCK worker: the
# worker does not need additional cache-helper functions exported separately.

.agera5_download_job <- function(job) {
  valid_zip <- function(path) {
    if (!file.exists(path)) return(FALSE)
    info <- file.info(path)
    if (is.na(info$size) || info$size <= 0) return(FALSE)
    listing <- try(utils::unzip(path, list = TRUE), silent = TRUE)
    !inherits(listing, "try-error") && nrow(listing) > 0 &&
      any(grepl("\\.nc$", listing$Name, ignore.case = TRUE) & listing$Length > 0)
  }

  promote <- function(source, dest) {
    if (!valid_zip(source)) return(FALSE)
    if (normalizePath(source, mustWork = FALSE) == normalizePath(dest, mustWork = FALSE)) {
      return(TRUE)
    }
    if (file.exists(dest)) unlink(dest)
    moved <- suppressWarnings(file.rename(source, dest))
    if (!moved) {
      moved <- file.copy(source, dest, overwrite = TRUE)
      if (moved) unlink(source)
    }
    isTRUE(moved) && valid_zip(dest)
  }

  # Recover successful transfers made by the legacy `*.zip.partial` request.
  if (!valid_zip(job$zip_dest)) {
    if (file.exists(job$zip_dest)) unlink(job$zip_dest)
    legacy <- unique(c(
      paste0(job$zip_dest, ".zip"),          # observed: foo.zip.zip
      paste0(job$zip_dest, ".partial"),
      paste0(job$zip_dest, ".partial.zip")
    ))
    for (candidate in legacy) {
      if (promote(candidate, job$zip_dest)) {
        message(sprintf("  AgERA5 recovered legacy cache artifact: %s -> %s",
                        basename(candidate), basename(job$zip_dest)))
        break
      }
    }
  }

  data_files <- .agera5_cached_files(job)
  if (length(data_files)) {
    return(list(ok = TRUE, cached = TRUE, job = job, data_files = data_files,
                message = sprintf("  AgERA5 cache hit (%s)", job$tag)))
  }

  .agera5_ensure_ecmwfr_key(quiet = TRUE)

  # Downloaded aside: an outdated file stays until a valid one takes its place.
  stage_dir <- tempfile(".agera5-request-", tmpdir = job$cache_dir)
  dir.create(stage_dir)
  on.exit(unlink(stage_dir, recursive = TRUE), add = TRUE)
  staged <- file.path(stage_dir, basename(job$zip_dest))
  req <- list(
    dataset_short_name = "sis-agrometeorological-indicators",
    variable = job$spec$var,
    year = as.character(job$yr),
    month = sprintf("%02d", 1:12),
    day = sprintf("%02d", 1:31),
    area = job$area,
    version = "2_0",
    target = basename(job$zip_dest)
  )
  if (!is.na(job$spec$sel_kind)) req[[job$spec$sel_kind]] <- job$spec$sel

  err <- NULL
  returned <- tryCatch(
    .provider_retry(function() ecmwfr::wf_request(request = req, path = stage_dir)),
    error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      err <<- conditionMessage(e)
      NULL
    }
  )

  # wf_request() returns the downloaded file name, whose extension ecmwfr may have changed.
  candidates <- c(staged, paste0(staged, c(".zip", ".partial.zip", ".partial")))
  if (is.character(returned)) candidates <- c(file.path(stage_dir, basename(returned[nzchar(returned)])), candidates)
  for (candidate in candidates) {
    if (!promote(candidate, job$zip_dest)) next
    unlink(job$unzip_dir, recursive = TRUE)                 # unpacked from the replaced file
    data_files <- .agera5_data_files(job$nc_dest, job$zip_dest, job$unzip_dir)
    return(list(ok = TRUE, cached = FALSE, job = job, data_files = data_files,
                message = sprintf("  AgERA5 downloaded (%s)", job$tag)))
  }

  list(ok = FALSE, cached = FALSE, job = job, data_files = character(),
       message = sprintf("  AgERA5 download failed (%s): %s",
                         job$tag,
                         if (is.null(err)) "no valid NetCDF archive returned" else err))
}

.agera5_download_timeseries_job <- function(job) .agera5_download_timeseries_impl(job)
