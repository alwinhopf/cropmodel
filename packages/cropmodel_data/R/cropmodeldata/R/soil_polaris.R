.polaris_conductivity_field <- function(value) {
  if (!is.finite(value) || value == -99) return("  -99")
  if (value < 0) stop("Negative conductivity")
  for (digits in 4:0) {
    token <- sub("^0[.]", ".", sprintf(paste0("%.", digits, "f"), value))
    if (nchar(token) <= 5 && (value == 0 || as.numeric(token) > 0)) return(sprintf("%5s", token))
  }
  stop("Conductivity cannot be represented in the soil field")
}

# ==============================================================================
#  SOIL HELPER: POLARIS (30 m probabilistic disaggregation of SSURGO, CONUS)
#  Filename: soil_polaris.R
#  Description: R twin of python/cropmodeldata/soil_polaris.py. Streams POLARIS
#    GeoTIFF tiles via GDAL /vsicurl (terra), derives DSSAT soil physics from
#    POLARIS's van Genuchten retention curve, and writes per-point .SOL files.
# ==============================================================================

POLARIS_BASE <- "http://hydrology.cee.duke.edu/POLARIS/PROPERTIES/v1.0"

.polaris_vars   <- c("clay", "sand", "silt", "bd", "om", "ph",
                     "theta_r", "theta_s", "alpha", "n", "ksat")
.polaris_log10  <- c("om", "alpha", "ksat", "hb")
.polaris_dlabel <- c("0_5", "5_15", "15_30", "30_60", "60_100", "100_200")
.polaris_dbot   <- c(5, 15, 30, 60, 100, 200)
.polaris_dctr   <- c(2.5, 10, 22.5, 45, 80, 150)

PSI_DUL_KPA <- 33
PSI_LL_KPA  <- 1500
.LL_FLOOR <- 0.02
.PAW_MIN  <- 0.04

polaris_tile <- function(lat, lon) {
  if (abs(lat - round(lat)) <= 1e-9) lat <- round(lat)
  if (abs(lon - round(lon)) <= 1e-9) lon <- round(lon)
  s <- floor(lat); w <- floor(lon)
  sprintf("lat%d%d_lon%d%d", s, s + 1L, w, w + 1L)
}

polaris_sample_points <- function(r, pts) {
  limits <- cbind(c(terra::xmin(r), terra::ymin(r)), c(terra::xmax(r), terra::ymax(r)))
  resolution <- terra::res(r)
  adjusted <- pts
  for (axis in 1:2) {
    inset <- max(abs(resolution[axis]) * 1e-7, 1e-10)
    near_lower <- abs(pts[, axis] - limits[axis, 1]) <= 1e-9
    near_upper <- abs(pts[, axis] - limits[axis, 2]) <= 1e-9
    adjusted[near_lower, axis] <- limits[axis, 1] + inset
    adjusted[near_upper, axis] <- limits[axis, 2] - inset
  }
  adjusted
}

polaris_backtransform <- function(var, value) {
  if (is.na(value)) return(NA_real_)
  if (var %in% .polaris_log10) 10^value else value
}

vg_theta <- function(psi_kpa, theta_r, theta_s, alpha, n) {
  soil_vg_theta(psi_kpa, theta_r, theta_s, alpha, n, alpha_units = "kPa^-1")
}

saxton_rawls <- function(sand_pct, clay_pct, om_pct) {
  soil_saxton_rawls(sand_pct, clay_pct, om_pct, policy = "strict")
}

water_limits <- function(theta_r, theta_s, alpha, n, sand = NA, clay = NA, om_pct = NA, policy = NULL, provenance = FALSE) {
  out <- soil_curve_limits(theta_r, theta_s, alpha, n, sand, clay, om_pct, policy)
  if (!provenance) out$hydraulic_provenance <- NULL
  out
}

ssks_cmhr <- function(ksat) {
  if (is.na(ksat)) return(-99)
  min(999, max(0, ksat))
}

format_dssat_sol_file_polaris <- function(site_data, output_dir,
                                          source_name = "POLARIS v1.0",
                                          source_tag = "p50") {
  if (nrow(site_data) == 0) stop("No soil layers found for this ID.")
  if (nrow(site_data) != 6L || !identical(sort(as.numeric(site_data$depth_bottom)), c(5,15,30,60,100,200)))
    stop("Incomplete POLARIS profile: expected unique depth bottoms 5,15,30,60,100,200 cm")
  if (any(!is.finite(as.matrix(site_data[, c("clay", "silt", "bd")]))))
    stop("Critical soil data (clay/silt/bulk density) all NA.")
  if(any(site_data$bd <= 0) || any(as.matrix(site_data[,c("clay","silt")]) < 0 |
                                   as.matrix(site_data[,c("clay","silt")]) > 100))
    stop("Invalid POLARIS bulk density or texture; no profile published")

  if (any(site_data$clay + site_data$silt > 100)) stop("POLARIS clay + silt exceeds 100 percent")
  hydraulic <- as.matrix(site_data[, c("SLLL", "SDUL", "SSAT"), drop = FALSE])
  if (!nrow(hydraulic) || any(!is.finite(hydraulic)) ||
      any(hydraulic[, 1] < 0 | hydraulic[, 1] >= hydraulic[, 2] |
          hydraulic[, 2] >= hydraulic[, 3] | hydraulic[, 3] > 1))
    stop("Invalid or missing soil hydraulic limits; profile must be regenerated from usable source data")
  soil_id <- as.character(site_data$ID[1])
  if (!dir.exists(output_dir)) dir.create(output_dir, recursive = TRUE)
  destination <- file.path(output_dir, paste0(soil_id, ".SOL"))
  filename <- tempfile(".profile-",tmpdir=output_dir)
  on.exit(if(file.exists(filename)) unlink(filename),add=TRUE)
  cat(sprintf("*SOILS: %s\n", source_name), file = filename)
  cat(sprintf("! Source: %s (statistic=%s)\n\n", source_name, source_tag), file = filename, append = TRUE)
  cat(sprintf("*%-10s  POLARIS       %9.3f %9.3f\n", substr(soil_id, 1, 10), site_data$latitude[1], site_data$longitude[1]), file = filename, append = TRUE)
  cat("@SITE        COUNTRY          LAT     LONG SCS FAMILY\n", file = filename, append = TRUE)
  cat(sprintf(" %-11s %-11s %8.3f %8.3f \n", substr(soil_id, 1, 11), "USA", site_data$latitude[1], site_data$longitude[1]), file = filename, append = TRUE)
  cat("@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE\n", file = filename, append = TRUE)
  cat("    BN   .13     6    .6    73     1     1 IB001 IB001 IB001\n", file = filename, append = TRUE)
  cat("@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC\n", file = filename, append = TRUE)
  site_data <- site_data[order(site_data$depth_bottom), ]
  for (i in seq_len(nrow(site_data))) {
    layer <- site_data[i, ]
    srgf <- exp(-0.02 * layer$depth_center); if (srgf < 0.02) srgf <- 0
    slhw <- if (is.na(layer$ph)) -99 else layer$ph
    cat(sprintf("%6d   -99 %5.3f %5.3f %5.3f %5.2f %5s %5.2f %5.2f %5.1f %5.1f   -99   -99 %5.1f   -99   -99   -99\n",
                as.integer(layer$depth_bottom), layer$SLLL, layer$SDUL, layer$SSAT,
                srgf, .polaris_conductivity_field(layer$SSKS), layer$bd, layer$oc_pct, layer$clay, layer$silt, slhw),
        file = filename, append = TRUE)
  }
  cat("\n", file = filename, append = TRUE)
  issue <- soil_file_issue(filename)
  if (!is.null(issue)) stop(issue)
  if (!file.rename(filename,destination)) stop("Could not publish POLARIS profile")
  soil_write_hydraulic_provenance(site_data, destination, source_name)
}

polaris_timeout_sec <- function() {
  x <- suppressWarnings(as.numeric(Sys.getenv("POLARIS_TIMEOUT_SEC", "45")))
  if (!is.finite(x) || x <= 0) 45 else x
}
polaris_retries <- function() {
  x <- suppressWarnings(as.integer(Sys.getenv("POLARIS_RETRIES", "3")))
  if (is.na(x) || x < 1L) 3L else x
}
# A tile has 66 layers; a few are read at the same time.
.polaris_connections <- function() {
  x <- suppressWarnings(as.integer(Sys.getenv("POLARIS_CONNECTIONS", "4")))
  if (is.na(x) || x < 1L) 4L else x
}
polaris_tile_source <- function(var, stat, depth_label, tile, cache_dir = NULL) {
  url <- sprintf("%s/%s/%s/%s/%s.tif", POLARIS_BASE, var, stat, depth_label, tile)
  if (is.null(cache_dir)) return(paste0("/vsicurl/", url))
  local <- file.path(cache_dir, var, stat, depth_label, paste0(tile, ".tif"))
  dir.create(dirname(local),recursive=TRUE,showWarnings=FALSE)
  guard <- filelock::lock(paste0(local,".lock"),timeout=240000)
  if(is.null(guard)) stop("Provider cache lock timed out")
  on.exit(filelock::unlock(guard),add=TRUE)
  if (file.exists(local)) {
    usable <- tryCatch({ r <- terra::rast(local); terra::extract(r, 1); TRUE },
                       error = function(e) FALSE)
    if (!usable) unlink(local)
  }
  if (!file.exists(local)) .download_file(url, local, attempts = polaris_retries(),
    total_seconds = polaris_timeout_sec(),
    valid = function(path) tryCatch({ terra::extract(terra::rast(path), 1); TRUE }, error = function(e) FALSE))
  local
}

# Normalize matrix coordinates to SpatVector so terra's ID=FALSE behavior is
# explicit and consistent across terra versions/platforms. The matrix extract
# method has a different formal signature and should not receive ID directly.
polaris_extract_values <- function(src, pts, n_expected, retries = polaris_retries()) {
  settings <- c(GDAL_HTTP_CONNECTTIMEOUT="10", GDAL_HTTP_TIMEOUT=as.character(polaris_timeout_sec()),
                GDAL_HTTP_MAX_RETRY="0", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR")
  if (!startsWith(src,"/vsicurl/")) {
    guard <- filelock::lock(paste0(src,".lock"),timeout=240000)
    if(is.null(guard)) stop("Provider cache lock timed out")
    on.exit(filelock::unlock(guard),add=TRUE)
  }
  last_error <- NULL
  for (attempt in seq_len(retries)) {
    ans <- tryCatch(.with_gdal_settings(settings, {
      # A missing tile is told from an unreachable server by GDAL's warning.
      r <- .stop_on_read_warning(terra::rast(src))
      sample_pts <- polaris_sample_points(r, pts)
      p <- terra::vect(data.frame(x = sample_pts[, 1], y = sample_pts[, 2]),
                       geom = c("x", "y"), crs = terra::crs(r))
      z <- .stop_on_read_warning(terra::extract(r, p, ID = FALSE))
      if (is.null(z) || ncol(z) < 1L) stop("terra::extract returned no value column")
      vals <- as.numeric(z[[1]])
      if (length(vals) != n_expected)
        stop(sprintf("terra::extract returned %d values for %d points", length(vals), n_expected))
      vals
    }), error = function(e) { last_error <<- e; NULL })
    if (!is.null(ans)) return(ans)
    if (startsWith(src, "/vsicurl/") && .polaris_tile_missing(last_error))
      return(structure(rep(NA_real_, n_expected), no_tile = TRUE))
    if (!startsWith(src, "/vsicurl/") && file.exists(src)) {
      # Only a verified raster read failure invalidates a local tile.
      unlink(src)
      break
    }
    if (attempt < retries) Sys.sleep(min(2^(attempt - 1L), 4))
  }
  warning(sprintf("POLARIS raster read failed after %d attempt(s): %s",
                  retries, conditionMessage(last_error)), call. = FALSE)
  structure(rep(NA_real_, n_expected), retryable = TRUE)
}

# POLARIS has no file for a tile that it does not cover.
.polaris_tile_missing <- function(error)
  inherits(error, "dssat_file_missing") || grepl("HTTP response code: 404", conditionMessage(error), fixed = TRUE)

# Values of every layer of a tile in long format. A tile that does not exist has missing
# values. A layer that stays unreadable raises the connectivity error: its values must not
# be left out, because the profile would then get default or estimated ones instead.
.polaris_read_tile <- function(tile, ids, pts, stat, cache_dir) {
  layers <- split(expand.grid(d = seq_along(.polaris_dlabel), var = .polaris_vars, stringsAsFactors = FALSE),
                  seq_len(length(.polaris_dlabel) * length(.polaris_vars)))
  read_layer <- function(layer) {
    failure <- "unreadable"
    values <- tryCatch({
      for (attempt in 1:2) {    # a cached tile that turns out to be broken is fetched once more
        src <- polaris_tile_source(layer$var, stat, .polaris_dlabel[layer$d], tile, cache_dir)
        values <- withCallingHandlers(polaris_extract_values(src, pts, length(ids)), warning = function(w) {
          failure <<- conditionMessage(w)
          invokeRestart("muffleWarning")
        })
        if (startsWith(src, "/vsicurl/") || file.exists(src)) break
      }
      values
    }, error = function(e) {
      failure <<- conditionMessage(e)
      structure(rep(NA_real_, length(ids)), retryable = !.polaris_tile_missing(e))
    })
    if (isTRUE(attr(values, "retryable"))) stop(structure(class = c("dssat_connectivity_error", "error", "condition"),
      list(call = NULL, message = sprintf("POLARIS transport/raster read failed: connection to %s/%s/%s: %s",
                                          layer$var, .polaris_dlabel[layer$d], tile, failure))))
    data.frame(ID = ids, prop = layer$var,
               depth_bottom = .polaris_dbot[layer$d], depth_center = .polaris_dctr[layer$d],
               value = vapply(as.numeric(values), function(v) polaris_backtransform(layer$var, v), numeric(1)),
               stringsAsFactors = FALSE)
  }
  cached <- !is.null(cache_dir) && all(file.exists(file.path(
    cache_dir, rep(.polaris_vars, each = length(.polaris_dlabel)), stat, .polaris_dlabel, paste0(tile, ".tif"))))
  do.call(rbind, .provider_map(layers, read_layer, if (cached) 1L else .polaris_connections()))
}

fetch_polaris <- function(gridfile, id_col, stat, cache_dir = NULL) {
  if (!requireNamespace("terra", quietly = TRUE)) stop("terra is required for POLARIS extraction.")
  gdf <- sf::st_transform(gridfile, 4326)
  coords <- sf::st_coordinates(gdf)
  lons <- coords[, 1]; lats <- coords[, 2]
  ids <- gridfile[[id_col]]
  tile_key <- mapply(polaris_tile, lats, lons)
  tiles <- unique(tile_key)
  message(sprintf("POLARIS: %d point(s), %d tile(s), %d raster reads per tile; timeout=%ss, retries=%d",
                  length(ids), length(tiles), length(.polaris_vars) * length(.polaris_dlabel),
                  polaris_timeout_sec(), polaris_retries()))
  out <- list()
  retryable_ids <- character()
  read_tile <- function(tile, sel, lons, lats) tryCatch(
    .polaris_read_tile(tile, ids[sel], cbind(lons, lats), stat, cache_dir),
    dssat_connectivity_error = function(e) {
      warning(conditionMessage(e), call. = FALSE)
      retryable_ids <<- union(retryable_ids, as.character(ids[sel]))
      NULL
    })
  for (tile_i in seq_along(tiles)) {
    sel <- which(tile_key == tiles[[tile_i]])
    message(sprintf("POLARIS tile %d/%d: %s (%d point%s)", tile_i, length(tiles), tiles[[tile_i]],
                    length(sel), if (length(sel) == 1L) "" else "s"))
    out[[tile_i]] <- read_tile(tiles[[tile_i]], sel, lons[sel], lats[sel])
  }
  result <- if (length(out)) do.call(rbind, out) else data.frame()
  # Fallback (+1e-4 deg) for points within 1e-3 deg of an integer tile seam
  # that returned all-NA values from the primary tile.
  if (!is.null(result) && nrow(result) > 0L) {
    seam_idxs <- which(abs(lons - round(lons)) <= 1e-3 | abs(lats - round(lats)) <= 1e-3)
    if (length(seam_idxs) > 0L) {
      retry_idxs <- Filter(function(i) {
        rows_i <- result[result$ID == ids[i], , drop = FALSE]
        nrow(rows_i) > 0L && all(is.na(rows_i$value))
      }, seam_idxs)
      if (length(retry_idxs) > 0L) {
        fb_lats <- vapply(retry_idxs, function(i) lats[i] + if (abs(lats[i] - round(lats[i])) <= 1e-3) 1e-4 else 0, numeric(1))
        fb_lons <- vapply(retry_idxs, function(i) lons[i] + if (abs(lons[i] - round(lons[i])) <= 1e-3) 1e-4 else 0, numeric(1))
        fb_tile_key <- mapply(polaris_tile, fb_lats, fb_lons)
        fb_out <- list()
        for (tile in unique(fb_tile_key)) {
          loc <- which(fb_tile_key == tile)
          fb_out[[tile]] <- read_tile(tile, retry_idxs[loc], fb_lons[loc], fb_lats[loc])
        }
        if (length(fb_out) > 0L) {
          fb_df <- do.call(rbind, fb_out)
          filled_ids <- unique(fb_df$ID[is.finite(fb_df$value)])
          if (length(filled_ids) > 0L) {
            result <- rbind(result[!(result$ID %in% filled_ids), , drop = FALSE],
                            fb_df[fb_df$ID %in% filled_ids, , drop = FALSE])
          }
        }
      }
    }
  }
  attr(result,"retryable_ids") <- retryable_ids
  result
}

.polaris_unavailable <- function() stop(structure(class = c("dssat_connectivity_error", "error", "condition"), list(
  call = NULL, message = "POLARIS connection failed: layers stayed unreadable. Run again to fetch the missing points.")))

process_soils_polaris <- function(gridfile, soilfile_csv_path, output_sol_dir,
                                  id_col, stat = "p50", cache_dir = NULL) {
  provider_prepare_output(output_sol_dir, "process_soils_polaris")
  if (!stat %in% c("p50", "mean", "mode", "p5", "p95")) stop(sprintf("Unknown POLARIS statistic: %s", stat))
  message(sprintf("--- POLARIS extraction (statistic=%s, CONUS 30 m) ---", stat))
  grid_wgs84 <- sf::st_transform(gridfile, 4326)
  cc <- sf::st_coordinates(grid_wgs84)
  tile_keys <- mapply(polaris_tile,cc[,2],cc[,1])
  if (length(unique(tile_keys)) > 1L) {
    mappings <- if(file.exists(soilfile_csv_path)) list(read.csv(soilfile_csv_path,colClasses="character")) else list()
    tiles <- unique(tile_keys); outages <- 0L
    for (tile in tiles) {
      subset <- gridfile[tile_keys==tile,,drop=FALSE]
      mapping <- tempfile(".polaris-map-",tmpdir=dirname(soilfile_csv_path))
      outages <- outages + 1L
      tryCatch({
        process_soils_polaris(subset,mapping,output_sol_dir,id_col,stat,cache_dir)
        outages <- 0L
      },error=function(e) {
        if (!inherits(e,"dssat_connectivity_error")) outages <<- 0L
        for(pid in as.character(subset[[id_col]])) record_provider_outcome(output_sol_dir,pid,classify_provider_error(e),conditionMessage(e))
        warning(sprintf("POLARIS tile %s failed; preserving completed tiles: %s",tile,conditionMessage(e)),call.=FALSE)
      })
      if(file.exists(mapping)) {mappings[[length(mappings)+1L]] <- read.csv(mapping,colClasses="character"); unlink(mapping)}
      if(length(mappings)) {
        merged <- dplyr::bind_rows(mappings); merged <- merged[!duplicated(merged$ID,fromLast=TRUE),,drop=FALSE]
        .polaris_publish_mapping(merged,soilfile_csv_path,output_sol_dir)
      }
      if (outages == min(3L, length(tiles))) {    # the server is down; do not wait for every tile
        for (pid in as.character(gridfile[[id_col]][match(tile_keys,tiles) > match(tile,tiles)]))
          record_provider_outcome(output_sol_dir,pid,"retryable","POLARIS server unavailable")
        .polaris_unavailable()
      }
    }
    return(invisible(NULL))
  }
  long_df <- fetch_polaris(gridfile, id_col, stat, cache_dir)
  for (pid in attr(long_df,"retryable_ids"))
    record_provider_outcome(output_sol_dir,pid,"retryable","POLARIS transport/raster read failed")
  if (is.null(long_df) || nrow(long_df) == 0) {
    if (length(attr(long_df,"retryable_ids"))) .polaris_unavailable()
    stop("No POLARIS data extracted (coords outside CONUS, or server unreachable).")
  }

  wide <- as.data.frame(tidyr::pivot_wider(long_df,
    id_cols = c("ID", "depth_bottom", "depth_center"), names_from = "prop", values_from = "value",
    values_fn = function(x) x[1]))
  for (v in .polaris_vars) if (!v %in% names(wide)) wide[[v]] <- NA_real_
  usable_ids <- unique(wide$ID[!is.na(wide$sand) | !is.na(wide$clay)])
  for (pid in setdiff(as.character(wide$ID), c(as.character(usable_ids), attr(long_df,"retryable_ids"))))
    record_provider_outcome(output_sol_dir,pid,"no_data","POLARIS has no texture at this location")
  wide <- wide[wide$ID %in% usable_ids, , drop = FALSE]
  if (nrow(wide) == 0) {
    if (length(attr(long_df,"retryable_ids"))) .polaris_unavailable()
    stop("No usable POLARIS data for any point.")
  }

  wide$oc_pct <- wide$om / 1.724
  wide$SSKS <- vapply(wide$ksat, ssks_cmhr, numeric(1))
  coords_df <- data.frame(ID = grid_wgs84[[id_col]], longitude = cc[, 1], latitude = cc[, 2], stringsAsFactors = FALSE)
  final_df <- merge(wide, coords_df, by = "ID")
  successful_ids <- character()
  if (!dir.exists(output_sol_dir)) dir.create(output_sol_dir, recursive = TRUE)
  log_path <- file.path(output_sol_dir, "soil_processing_errors.log")
  cat(sprintf("Log started: %s\n", Sys.time()), file = log_path, append=TRUE)

  success <- 0; errors <- 0
  for (uid in unique(final_df$ID)) {
    subset_df <- final_df[final_df$ID == uid, , drop = FALSE]
    res <- tryCatch({
      # Isolate hydraulic derivation as well as writing: one bad point must
      # never discard usable profiles elsewhere in the batch.
      lim <- mapply(function(tr, ts, al, nn, sa, cl, om)
        water_limits(tr, ts, al, nn, sand = sa, clay = cl, om_pct = om, provenance = TRUE),
        subset_df$theta_r, subset_df$theta_s, subset_df$alpha, subset_df$n,
        subset_df$sand, subset_df$clay, subset_df$om, SIMPLIFY = FALSE)
      for (key in c("SLLL", "SDUL", "SSAT")) subset_df[[key]] <- vapply(lim, `[[`, numeric(1), key)
      subset_df$hydraulic_provenance <- vapply(lim, `[[`, character(1), "hydraulic_provenance")
      format_dssat_sol_file_polaris(subset_df, output_sol_dir, source_tag = stat)
      TRUE
    },
                    error = function(e) {
                      reason <- .soil_unusable(e)
                      cat(sprintf("ID: %s | Error: %s\n", uid, reason), file = log_path, append = TRUE)
                      record_provider_outcome(output_sol_dir, uid, "no_data", reason)
                      FALSE
                    })
    if (isTRUE(res)) { success <- success + 1; successful_ids <- c(successful_ids, as.character(uid)) } else errors <- errors + 1
  }
  .polaris_publish_mapping(data.frame(ID=successful_ids, SOIL_ID=successful_ids), soilfile_csv_path, output_sol_dir)
  message(sprintf("POLARIS processing complete. Success: %d, Errors: %d", success, errors))
  invisible(NULL)
}

.polaris_publish_mapping <- function(frame, path, output_sol_dir) {
  keep <- vapply(as.character(frame$SOIL_ID), function(uid)
    is.null(soil_file_issue(file.path(output_sol_dir, paste0(uid, ".SOL")))), logical(1))
  stage <- tempfile(".polaris-map-", tmpdir=dirname(path))
  on.exit(unlink(stage), add=TRUE)
  utils::write.csv(frame[keep,,drop=FALSE], stage, row.names=FALSE)
  if (!file.rename(stage, path)) stop("Could not atomically publish POLARIS mapping")
}
