# Internal helpers for local-raster soil sources.

SOIL_RASTER_DEPTHS <- data.frame(
  token = c("0_5", "5_15", "15_30", "30_60", "60_100", "100_200"),
  bottom = c(5, 15, 30, 60, 100, 200),
  center = c(2.5, 10, 22.5, 45, 80, 150)
)

soil_find_raster <- function(root, tokens, depth_token = NULL) {
  files <- list.files(root, pattern = "\\.(tif|tiff|vrt)$", full.names = TRUE,
                      recursive = TRUE, ignore.case = TRUE)
  base <- tolower(basename(files))
  # Match literal property tokens, not substrings (sat must not select ksat).
  hit <- Reduce(`&`, lapply(tolower(tokens), function(t)
    grepl(paste0("(^|[^a-z0-9])\\Q", t, "\\E($|[^a-z0-9])"), base, perl = TRUE)))
  if (!is.null(depth_token)) {
    depth_pattern <- paste0("(^|[^a-z0-9])", gsub("_", "[_-]", tolower(depth_token), fixed = TRUE), "(cm)?($|[^a-z0-9])")
    hit <- hit & grepl(depth_pattern, base)
  }
  if (sum(hit) > 1L) stop("Ambiguous soil rasters: ", paste(files[hit], collapse = ", "))
  if (any(hit)) files[which(hit)[1]] else NA_character_
}

soil_sample_raster <- function(path, pts_vect, scale = 1) {
  if (is.na(path) || !file.exists(path)) return(rep(NA_real_, nrow(pts_vect)))
  r <- terra::rast(path)
  if (!nzchar(terra::crs(r))) stop("Soil raster has no CRS: ", path)
  pts <- terra::project(pts_vect, terra::crs(r))
  vals <- as.numeric(terra::extract(r, pts, ID = FALSE)[, 1])
  vals * scale
}

# Evaluate expr with GDAL settings that are put back afterwards.
.with_gdal_settings <- function(settings, expr) {
  old <- Sys.getenv(names(settings), unset = NA_character_, names = TRUE)
  on.exit({
    Sys.unsetenv(names(old)[is.na(old)])
    if (any(!is.na(old))) do.call(Sys.setenv, as.list(old[!is.na(old)]))
  })
  do.call(Sys.setenv, as.list(settings))
  expr
}

# GDAL reports an unreadable part of a file as a warning and returns missing values.
.stop_on_read_warning <- function(expr) withCallingHandlers(expr, warning = function(w) {
  if (grepl("HTTP|SSL|curl|failed|I/O|IReadBlock|TIFF|ReadEncodedStrip|read error|range downloading|connection|timed? ?out",
            conditionMessage(w), ignore.case = TRUE)) stop(conditionMessage(w), call. = FALSE)
})

# Values of a GeoTIFF on a web server at points: a matrix with a column per band. A file
# that stays unreadable raises the connectivity error, so that an outage never looks like
# a place without soil data.
soil_sample_remote <- function(url, pts_vect, bands = 1L, attempts = 4L, delay_seconds = 5) {
  source <- paste0("/vsicurl/", url)
  settings <- c(GDAL_DISABLE_READDIR_ON_OPEN = "EMPTY_DIR", GDAL_HTTP_CONNECTTIMEOUT = "30", GDAL_HTTP_TIMEOUT = "120")
  .provider_retry(function() {
    values <- tryCatch(.with_gdal_settings(settings, .stop_on_read_warning({
      r <- terra::rast(source)[[seq_len(bands)]]
      if (!nzchar(terra::crs(r))) stop("Soil raster has no CRS")
      as.matrix(terra::extract(r, terra::project(pts_vect, terra::crs(r)), ID = FALSE))
    })), error = function(e) {
      settings[["CPL_VSIL_CURL_NON_CACHED"]] <<- source    # read it anew, not from GDAL's cache
      stop("connection failed or file unreadable: ", url, ": ", conditionMessage(e), call. = FALSE)
    })
    unname(values)
  }, attempts = attempts, delay_seconds = delay_seconds)
}

soil_texture_to_pct <- function(cls) {
  table <- rbind(c(92,5,3), c(82,12,6), c(65,25,10), c(43,39,18),
                 c(20,65,15), c(10,80,10), c(52,7,41), c(45,15,40),
                 c(32,34,34), c(20,40,40), c(10,34,56), c(22,20,58))
  if (is.na(cls)) return(c(NA_real_, NA_real_, NA_real_))
  idx <- as.integer(round(cls))
  if (idx < 1 || idx > nrow(table)) return(c(NA_real_, NA_real_, NA_real_))
  table[idx, ]
}

soil_write_mapping <- function(ids, output_csv_path) {
  stage <- tempfile(".mapping-", tmpdir = dirname(output_csv_path))
  on.exit(unlink(stage), add = TRUE)
  utils::write.csv(data.frame(ID = ids, SOIL_ID = ids), stage, row.names = FALSE)
  if (!file.rename(stage, output_csv_path)) stop("Soil mapping publication failed")
}

# Why the values of a point are unusable. An error of the disk is no property of the point.
.soil_unusable <- function(error) {
  if (grepl("cannot open|cannot publish|publication failed", conditionMessage(error), ignore.case = TRUE)) stop(error)
  conditionMessage(error)
}

# on_error(pid, error) handles a profile that cannot be written; by default it stops the run.
soil_write_profiles <- function(df, output_sol_dir, source_name, source_tag,
                                on_error = function(pid, error) stop(error)) {
  for (uid in unique(df$ID)) tryCatch(
    format_dssat_sol_file(df[df$ID == uid, , drop = FALSE], output_sol_dir,
                          source_name = source_name, source_tag = source_tag),
    error = function(e) on_error(uid, e))
}

# Write a .SOL file for every usable profile, and the mapping of those points. convert adds
# the DSSAT water limits. A point with a missing horizon or unusable values is skipped and
# recorded as "no data": it neither becomes a thinner soil nor stops the other points.
# Stops only when no point is usable. Returns the written IDs.
soil_publish_profiles <- function(df, convert, output_sol_dir, output_csv_path, label,
                                  source_name, source_tag, expected_depths = NULL,
                                  required = character()) {
  for (column in union(required, "depth_bottom"))
    df[[column]] <- suppressWarnings(as.numeric(as.character(df[[column]])))
  df$ID <- as.character(df$ID)
  sites <- split(df, factor(df$ID, unique(df$ID)))
  complete <- vapply(sites, function(site) is.null(expected_depths) ||
    (identical(sort(site$depth_bottom, na.last = TRUE), sort(as.numeric(expected_depths))) &&
       all(is.finite(as.matrix(site[, required, drop = FALSE])))), logical(1))
  skipped <- rep(list("incomplete profile; missing required layers/properties"), sum(!complete))
  names(skipped) <- names(sites)[!complete]
  incomplete <- length(skipped)
  skip <- function(pid, error) skipped[[pid]] <<- .soil_unusable(error)
  sites <- sites[complete]
  if (length(sites)) {
    # Together, because a transfer-function model is slow to start.
    converted <- tryCatch(convert(do.call(rbind, unname(sites))), error = function(e) {
      .soil_unusable(e)
      do.call(rbind, unname(lapply(names(sites), function(pid)
        tryCatch(convert(sites[[pid]]), error = function(e) { skip(pid, e); NULL }))))
    })
    if (!is.null(converted)) soil_write_profiles(converted, output_sol_dir, source_name, source_tag, on_error = skip)
  }
  written <- setdiff(names(sites), names(skipped))
  for (pid in names(skipped)) {
    warning(label, " point ", pid, ": ", skipped[[pid]], call. = FALSE)
    if (length(written) || length(skipped) == incomplete)    # otherwise the settings may be at fault
      record_provider_outcome(output_sol_dir, pid, "no_data", skipped[[pid]])
  }
  if (!length(written) && length(skipped) == incomplete)
    stop("No complete ", label, " profiles: no data for the required layers/properties")
  if (!length(written))
    stop("No usable ", label, " profiles; the last point failed with: ", skipped[[length(skipped)]])
  soil_write_mapping(written, output_csv_path)
  invisible(written)
}

soil_add_physics <- function(df) {
  soil_resolve_frame(df)
}
