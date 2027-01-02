# ==============================================================================
#  SOIL HELPER: gNATSGO (USDA gridded National Soil Survey) -- SMART RESUME
#  Filename: soil_gnatsgo.R   (R twin of python/cropmodeldata/soil_gnatsgo.py)
# ==============================================================================
#
#  WHY gNATSGO over SSURGO: gNATSGO is a complete, gap-free 30 m soil grid for the
#  conterminous US (SSURGO + STATSGO2 + Raster Soil Surveys). It has a map unit
#  EVERYWHERE there is land, filling the "no-coverage" holes plain SSURGO leaves.
#  Where the underlying map unit is the SSURGO one (most cropland) the profile is
#  IDENTICAL to SSURGO -- this module reuses soil_ssurgo.R's tabular query, soil
#  physics (Saxton & Rawls) and .SOL layout so the two are byte-comparable there.
#
#  ACCESS (two public services, no key):
#   1. Map-unit key at a point -- SoilWeb Web Coverage Service (owned request)
#      (same 30 m gNATSGO mukey grid the Python module fetches over raw WCS).
#   2. Tabular soil properties for that mukey -- USDA Soil Data Access (SDA), the
#      same endpoint soil_ssurgo.R uses (SDA hosts SSURGO + STATSGO2 tabular).
#  A few gNATSGO Raster-Soil-Survey mukeys are not in SDA; those are logged as
#  "no-tabular".
#
#  Depends on soil_ssurgo.R being sourced first (robust_SDA_query,
#  calculate_soil_properties) -- guaranteed inside the package namespace.
# ==============================================================================


# --- gNATSGO mukeys at WGS84 points via the SoilWeb WCS -----------------------
# Uses the same raw WCS request as Python; replaces the obsolete mapfile used by
# some installed soilDB::mukey.wcs versions. Points in the same 60 km tile of the
# native 30 m grid share one request.
.GNATSGO_ORIGIN <- c(x = -2356125, y = 3172575)            # upper-left corner, EPSG:5070
.GNATSGO_SHAPE <- c(rows = 97053, cols = 153996)
.GNATSGO_TILE_CELLS <- 2000

.gnatsgo_wcs_raster <- function(xmin, xmax, ymin, ymax) {
  url <- paste0("https://casoilresource.lawr.ucdavis.edu/cgi-bin/mapserv",
    "?map=/data1/website/wcs/mukey-grids.map&SERVICE=WCS&VERSION=2.0.1&REQUEST=GetCoverage",
    "&COVERAGEID=gnatsgo&FORMAT=image/tiff&SUBSETTINGCRS=EPSG:5070",
    sprintf("&SUBSET=x(%.0f,%.0f)&SUBSET=y(%.0f,%.0f)", xmin, xmax, ymin, ymax),
    "&RESOLUTION=x(30)&RESOLUTION=y(30)&GEOTIFF:COMPRESSION=DEFLATE")
  path <- tempfile(fileext=".tif")
  on.exit(unlink(path))
  response <- .http_get(url,httr::timeout(120),httr::write_disk(path,overwrite=TRUE))
  httr::stop_for_status(response)
  magic <- readBin(path,"raw",n=2)
  if (!identical(magic,charToRaw("II")) && !identical(magic,charToRaw("MM")))
    stop("gNATSGO WCS returned a non-raster response")
  r <- terra::rast(path)
  terra::setValues(r,terra::values(r))  # Retain the raster after temp cleanup.
}

# Map unit key of each native cell (data frame with row and col, 0-based, of one tile) as
# list(ok, mukey, error); mukey NA means "no map unit here".
.gnatsgo_tile_mukeys <- function(cells, max_retries = 3, retry_delay_seconds = 5) {
  top <- min(cells$row); left <- min(cells$col)
  # The server answers a request for fewer than two cells a side with an error.
  height <- max(max(cells$row) - top + 1, 2); width <- max(max(cells$col) - left + 1, 2)
  x <- .GNATSGO_ORIGIN[["x"]] + left * 30; y <- .GNATSGO_ORIGIN[["y"]] - top * 30
  for (attempt in seq_len(max_retries)) {
    values <- tryCatch({
      r <- .gnatsgo_wcs_raster(x, x + width * 30, y - height * 30, y)
      if (!inherits(r, "SpatRaster") || terra::nrow(r) != height || terra::ncol(r) != width)
        stop("WCS extraction failed: WCS returned no raster of ", height, " x ", width, " cells")
      terra::values(r, mat = FALSE)[(cells$row - top) * width + cells$col - left + 1]
    }, error = function(e) e)
    if (!inherits(values, "error")) break
    if (attempt < max_retries) Sys.sleep(retry_delay_seconds)
  }
  if (inherits(values, "error"))
    return(rep(list(list(ok = FALSE, mukey = NA_character_, error = trimws(conditionMessage(values)))), nrow(cells)))
  values[!is.finite(values) | values <= 0 | values >= 2147483647] <- NA
  lapply(values, function(value) list(
    ok = TRUE, mukey = if (is.na(value)) NA_character_ else sprintf("%.0f", value), error = NA_character_))
}

# list(ok, mukey, error) for the gNATSGO map unit at each point, in the given order.
.gnatsgo_mukeys <- function(lats, lons, cl = NULL, ...) {
  if (!requireNamespace("terra", quietly = TRUE))
    return(rep(list(list(ok = FALSE, mukey = NA_character_, error = "package 'terra' not installed")), length(lats)))
  points <- sf::st_as_sf(data.frame(x = lons, y = lats), coords = c("x", "y"), crs = 4326)
  xy <- sf::st_coordinates(sf::st_transform(points, 5070))
  cells <- data.frame(i = seq_along(lats), row = floor((.GNATSGO_ORIGIN[["y"]] - xy[, 2]) / 30),
                      col = floor((xy[, 1] - .GNATSGO_ORIGIN[["x"]]) / 30))
  # The server refuses requests beyond its grid; such points have no map unit either.
  results <- rep(list(list(ok = TRUE, mukey = NA_character_, error = NA_character_)), length(lats))
  lost <- !is.finite(cells$row) | !is.finite(cells$col)          # not a statement about the soil
  results[lost] <- list(list(ok = FALSE, mukey = NA_character_, error = "coordinate transformation failed"))
  cells <- cells[!lost & cells$row >= 0 & cells$col >= 0 &
                   cells$row < .GNATSGO_SHAPE[["rows"]] & cells$col < .GNATSGO_SHAPE[["cols"]], ]
  if (!nrow(cells)) return(results)
  tiles <- unname(split(cells, paste(cells$row %/% .GNATSGO_TILE_CELLS, cells$col %/% .GNATSGO_TILE_CELLS)))
  each_tile <- if (length(tiles) > 1L) function(...) pbapply::pblapply(..., cl = cl) else lapply
  found <- each_tile(tiles, .gnatsgo_tile_mukeys, ...)
  for (k in seq_along(tiles))    # NULL after a crashed worker: look up again
    results[tiles[[k]]$i] <- if (is.list(found[[k]])) found[[k]] else list(NULL)
  results
}

gnatsgo_mukey_at_point <- function(lat, lon, max_retries = 3, retry_delay_seconds = 5)
  .gnatsgo_mukeys(lat, lon, max_retries = max_retries, retry_delay_seconds = retry_delay_seconds)[[1]]


# --- DSSAT .SOL writer (gNATSGO-labelled; identical column layout to SSURGO) ---
format_dssat_soil_gnatsgo <- function(profile_data, output_dir) {
  .soil_data_step(soil_validate_usda_profile(profile_data))
  soil_id <- as.character(profile_data$ID[1])
  filename <- file.path(output_dir, paste0(soil_id, ".SOL"))
  if (is.null(soil_file_issue(filename))) return()

  destination <- filename
  filename <- tempfile(".soil-", tmpdir = output_dir)
  on.exit(unlink(filename), add = TRUE)
  cat("*SOILS: USA gNATSGO Soil Profiles\n", file = filename)
  cat("! Generated from gNATSGO (SoilWeb WCS mukey grid + USDA SDA tabular)\n\n",
      file = filename, append = TRUE)
  profile_depth <- max(as.numeric(sub(".*-", "", sub("cm", "", profile_data$depth_range))))
  cat(sprintf("*%-10s  %-11s %-5s %5.0f %s\n",
              soil_id, "gNATSGO", "-99", profile_depth, "gNATSGO profile"),
      file = filename, append = TRUE)
  cat("@SITE        COUNTRY          LAT     LONG SCS FAMILY\n", file = filename, append = TRUE)
  cat(sprintf(" %-11s %-11s %8.3f %8.3f \n",
              soil_id, "USA", profile_data$latitude[1], profile_data$longitude[1]),
      file = filename, append = TRUE)
  cat("@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE\n", file = filename, append = TRUE)
  cat("    BN   .13     6    .6    73     1     1 IB001 IB001 IB001\n", file = filename, append = TRUE)
  cat("@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC\n",
      file = filename, append = TRUE)

  profile_data %>%
    dplyr::mutate(depth_num = as.numeric(sub(".*-", "", sub("cm", "", depth_range)))) %>%
    dplyr::arrange(depth_num) %>%
    dplyr::group_walk(function(layer, key) {
      depth_val <- layer$depth_num
      slll <- sub("^0", " ", sprintf("%5.3f", layer$SLLL))
      sdul <- sub("^0", " ", sprintf("%5.3f", layer$SDUL))
      ssat <- sub("^0", " ", sprintf("%5.3f", layer$SSAT))
      depth_format <- sprintf("%6d", depth_val)
      ssks_val <- if ("SSKS" %in% names(layer)) suppressWarnings(as.numeric(layer$SSKS)) else rep(NA_real_, nrow(layer))
      ssks_str <- ifelse(is.finite(ssks_val) & ssks_val > 0,
                         .format_wth_value(pmin(999.0, ssks_val), 2L),
                         "   -99")
      cat(paste0(sprintf("%s   -99 %s %s %s  1.00%s %5.2f %5.2f %5.1f %5.1f   -99   -99   -99   -99   -99   -99\n",
                         depth_format, slll, sdul, ssat, ssks_str,
                         layer$bulk_density, layer$om_pct / 1.724, layer$clay_pct, layer$silt_pct),
                 collapse = ""),
          file = filename, append = TRUE)
    })
  cat("\n", file = filename, append = TRUE)
  issue <- soil_file_issue(filename)
  if (!is.null(issue)) .soil_data_step(stop(issue))
  if (!file.rename(filename, destination)) stop("Cannot atomically publish soil file")
  profile_data$depth_bottom <- as.numeric(sub(".*-", "", sub("cm", "", profile_data$depth_range)))
  soil_write_hydraulic_provenance(profile_data, destination, "USDA")
}


# Look up every mukey, then batch the SDA tables. A single
# point keeps the plain per-point queries.
.gnatsgo_prefetch <- function(rows, lat_col, long_col, cl = NULL) {
  if (length(rows) < 2L) return(rows)
  column <- function(name) vapply(rows, function(row) as.numeric(row[[name]]), numeric(1))
  lookups <- .gnatsgo_mukeys(column(lat_col), column(long_col), cl)
  found <- lapply(lookups, function(x) if (isTRUE(x$ok) && !is.na(x$mukey)) x$mukey)
  tables <- .sda_mapunit_tables(unlist(found), robust_SDA_query, cl)
  Map(function(row, lookup, mukey) {
    attr(row, "prefetched") <- c(list(lookup = lookup), .sda_point_answers(mukey, tables))
    row
  }, rows, lookups, found)
}


# --- Main processing function -------------------------------------------------
# Signature mirrors process_soils_ssurgo exactly.
process_soils_gnatsgo <- function(grid_points, output_dir_csv, output_dir_individual, n_cores,
                                  id_col, lat_col, long_col, format_sql_func = NULL) {
  provider_prepare_output(output_dir_individual, "process_soils_gnatsgo")

  message("Starting gNATSGO Processing (Smart Resume Mode)...")
  dir.create(output_dir_individual, recursive = TRUE, showWarnings = FALSE)

  if (missing(format_sql_func) || is.null(format_sql_func) || !is.function(format_sql_func)) {
    format_sql_func <- function(vec) {
      vals <- unique(stats::na.omit(as.character(vec)))
      if (length(vals) == 0) return("('')")
      paste0("('", paste(gsub("'", "''", vals), collapse = "','"), "')")
    }
  }

  grid_df <- grid_points %>% sf::st_drop_geometry() %>% as.data.frame()
  if (!lat_col %in% names(grid_df))  grid_df[[lat_col]]  <- sf::st_coordinates(grid_points)[, 2]
  if (!long_col %in% names(grid_df)) grid_df[[long_col]] <- sf::st_coordinates(grid_points)[, 1]

  if (dir.exists(output_dir_individual)) {
    existing_files <- tools::file_path_sans_ext(list.files(output_dir_individual, pattern = "\\.SOL$"))
    existing_files <- existing_files[vapply(existing_files, function(uid)
      is.null(soil_file_issue(file.path(output_dir_individual, paste0(uid, ".SOL")))), logical(1))]
    missing_mask <- !(as.character(grid_df[[id_col]]) %in% existing_files)
    points_to_process <- grid_df[missing_mask, ]
    n_total <- nrow(grid_df); n_process <- nrow(points_to_process)
    message(sprintf("Resume Check: Found %d existing profiles. Processing %d remaining points.",
                    n_total - n_process, n_process))
    if (n_process == 0) {
      message("All soil profiles already exist. Skipping gNATSGO processing.")
      return(TRUE)
    }
  } else {
    points_to_process <- grid_df
    message(sprintf("First Run: Processing all %d points.", nrow(points_to_process)))
  }

  # --- Worker: WCS mukey lookup, then SSURGO-identical tabular path ----------
  process_point <- function(point_data_row) {
    ID   <- as.character(point_data_row[[id_col]])
    LATv <- point_data_row[[lat_col]]
    LONv <- point_data_row[[long_col]]
    fail <- function(reason) list(.fail = TRUE, ID = ID,
                                  latitude = LATv, longitude = LONv, reason = reason)

    # 1. gNATSGO mukey at the point (WCS grid)
    pre <- attr(point_data_row, "prefetched")
    mk <- if (is.null(pre$lookup)) gnatsgo_mukey_at_point(LATv, LONv) else pre$lookup
    if (!isTRUE(mk$ok))
      return(fail(sprintf("network: gNATSGO WCS lookup failed after retries (%s)",
                          if (is.na(mk$error)) "no detail" else mk$error)))
    if (is.na(mk$mukey))
      return(fail("no-coverage: no gNATSGO map unit at this location (water / outside CONUS)"))
    mukey <- mk$mukey

    # 2. Bedrock depth
    bq <- .sda_mapunit_rows(pre$bedrock, .sda_bedrock_sql, format_sql_func(mukey))
    if (!isTRUE(bq$ok))
      # An unknown depth must not become a valid-looking 200 cm profile.
      return(fail(sprintf("network: SDA bedrock query failed after retries (%s)",
                          if (is.na(bq$error)) "no detail" else bq$error)))
    bedrock_depth <- 200
    if (!is.null(bq$data)) {
      bd <- as.data.frame(bq$data)
      bd_vals <- suppressWarnings(as.numeric(bd$brockdepmin))
      bd_vals <- bd_vals[is.finite(bd_vals)]
      if (length(bd_vals) > 0) bedrock_depth <- min(bd_vals)
    }
    if (!is.finite(bedrock_depth) || is.na(bedrock_depth) || bedrock_depth <= 0) bedrock_depth <- 200

    all_layers <- list("0-5cm"=c(0,5), "5-20cm"=c(5,20), "20-35cm"=c(20,35),
                       "35-50cm"=c(35,50), "50-65cm"=c(50,65), "65-80cm"=c(65,80),
                       "80-95cm"=c(80,95), "95-110cm"=c(95,110), "110-125cm"=c(110,125),
                       "125-140cm"=c(125,140), "140-155cm"=c(140,155), "155-170cm"=c(155,170),
                       "170-185cm"=c(170,185), "185-200cm"=c(185,200))
    valid_layers <- all_layers[sapply(all_layers, function(x) x[1] < bedrock_depth)]
    if (length(valid_layers) > 0) {
      last <- length(valid_layers)
      if (valid_layers[[last]][2] > bedrock_depth) valid_layers[[last]][2] <- bedrock_depth
      names(valid_layers)[last] <- paste0(valid_layers[[last]][1], "-", valid_layers[[last]][2], "cm")
    } else {
      valid_layers <- list(); valid_layers[[paste0("0-", bedrock_depth, "cm")]] <- c(0, bedrock_depth)
    }

    # 3. Horizon properties (SDA)
    pq <- .sda_mapunit_rows(pre$horizons, .sda_horizon_sql, format_sql_func(mukey))
    if (!isTRUE(pq$ok))
      return(fail(sprintf("network: SDA horizon query failed after retries (%s)",
                          if (is.na(pq$error)) "no detail" else pq$error)))
    props <- as.data.frame(pq$data)
    if (nrow(props) == 0) {
      # Distinguish a non-soil unit from a Raster-Soil-Survey mukey absent in SDA.
      nm <- .sda_mapunit_rows(pre$names, .sda_mapunit_name_sql, format_sql_func(mukey))
      has_mu <- isTRUE(nm$ok) && !is.null(nm$data) && nrow(as.data.frame(nm$data)) > 0
      if (!has_mu)
        return(fail(sprintf("no-tabular: gNATSGO mukey %s not found in SDA (likely a Raster Soil Survey unit)", mukey)))
      muname <- paste(unique(stats::na.omit(as.data.frame(nm$data)$muname)), collapse = "; ")
      return(fail(sprintf("no-soil: map unit has no soil horizons%s -- typically Water / Urban / Pits / Rock outcrop (mukey %s)",
                          if (nzchar(muname)) sprintf(" [%s]", muname) else "", mukey)))
    }

    results_list <- lapply(names(valid_layers), function(layer_name) {
      d <- valid_layers[[layer_name]]
      cp <- calculate_soil_properties(props, d[1], d[2])
      if (nrow(cp) > 0) cp$depth_range <- layer_name
      cp
    })
    results_list <- results_list[sapply(results_list, function(x) !is.null(x) && nrow(x) > 0)]
    if (length(results_list) == 0)
      return(fail(sprintf("no-layers: horizon data present but no usable layers after depth filtering (bedrock %s cm)", bedrock_depth)))

    results_df <- do.call(rbind, results_list)
    results_df <- results_df %>% dplyr::mutate(
      ID = ID, longitude = LONv, latitude = LATv, bedrock_depth_cm = bedrock_depth,
      hydraulic = NULL
    )
    results_df <- .soil_data_step(soil_usda_hydraulics(results_df))
    format_dssat_soil_gnatsgo(results_df, output_dir_individual)
    results_df
  }

  # As in Python, a point that raises an error is logged and the run carries on.
  process_point_wrapper <- function(point_data_row) tryCatch(
    process_point(point_data_row),
    error = function(e) .soil_point_failure(e, point_data_row[[id_col]], point_data_row[[lat_col]], point_data_row[[long_col]]))

  total_points <- nrow(points_to_process)
  CHUNK_SIZE <- 10000
  num_chunks <- ceiling(total_points / CHUNK_SIZE)
  message(sprintf("Processing batch of %d points in %d chunks...", total_points, num_chunks))

  # WCS + SDA are network-bound; cap concurrency below the SSURGO ceiling.
  n_cores <- max(1L, min(n_cores, 8L))
  if (.Platform$OS.type == "windows" && n_cores > 1L) {
    cl <- parallel::makeCluster(n_cores)
    on.exit(try(parallel::stopCluster(cl), silent = TRUE), add = TRUE)
    parallel::clusterEvalQ(cl, { library(soilDB); library(sf); library(terra); library(dplyr) })
    helper_env <- parent.env(environment())
    if (!isNamespace(helper_env)) {
      helper_names <- ls(helper_env, all.names = TRUE)
      helper_names <- helper_names[vapply(helper_names, function(nm) is.function(get(nm, envir=helper_env)), logical(1))]
      parallel::clusterExport(cl, helper_names, envir=helper_env)
    }
    parallel::clusterExport(cl, varlist = c("process_point_wrapper", "gnatsgo_mukey_at_point", ".GNATSGO_ORIGIN",
                                            ".saxton_rawls_ssks",
                                            "robust_SDA_query", "calculate_soil_properties", "soil_attribute_mean", "soil_validate_usda_profile",
                                            "format_dssat_soil_gnatsgo", "output_dir_individual",
                                            "id_col", "lat_col", "long_col", "format_sql_func"),
                            envir = environment())
  } else {
    # Avoid fork after native GIS/network libraries initialize on macOS.
    cl <- if (.soil_use_fork(n_cores)) n_cores else NULL
  }

  all_fails <- list()
  for (i in 1:num_chunks) {
    start_idx <- (i - 1) * CHUNK_SIZE + 1
    end_idx <- min(i * CHUNK_SIZE, total_points)
    message(sprintf("  > Chunk %d/%d (Points %d - %d)", i, num_chunks, start_idx, end_idx))
    chunk_data <- points_to_process[start_idx:end_idx, ]
    chunk_list <- split(chunk_data, seq(nrow(chunk_data)))
    chunk_results <- list()
    for (block in .sda_blocks(chunk_list, .sda_points_per_block)) {
      block <- .gnatsgo_prefetch(block, lat_col, long_col, cl)
      chunk_results <- c(chunk_results, .soil_each_point(block, process_point_wrapper, cl, function(row)
        .soil_point_failure(simpleError(.soil_worker_ended), row[[id_col]], row[[lat_col]], row[[long_col]])))
    }

    is_fail <- function(x) is.list(x) && isTRUE(x[[".fail"]])
    all_fails     <- c(all_fails, Filter(is_fail, chunk_results))
    valid_results <- Filter(function(x) !is.null(x) && !is_fail(x), chunk_results)
    if (length(valid_results) > 0) {
      chunk_df <- dplyr::bind_rows(valid_results)
      # Surface wilting-point clamps in the run log, then drop the helper column.
      if ("SLLL_raw" %in% names(chunk_df)) {
        clamped <- chunk_df[!is.na(chunk_df$SLLL_raw) & chunk_df$SLLL_raw < 0.02, ]
        if (nrow(clamped) > 0) {
          ids <- unique(as.character(clamped$ID))
          message(sprintf("[gNATSGO] SLLL floored to 0.020 on %d layer(s) across %d point(s) (negative/low Saxton-Rawls wilting point; sandy soils): %s",
                          nrow(clamped), length(ids), paste(ids, collapse = ", ")))
        }
        chunk_df$SLLL_raw <- NULL
      }
      # Surface field-capacity raises (minimum available-water enforcement) too.
      if ("SDUL_raw" %in% names(chunk_df)) {
        raised <- chunk_df[!is.na(chunk_df$SDUL_raw) & (chunk_df$SDUL - chunk_df$SDUL_raw) > 1e-9, ]
        if (nrow(raised) > 0) {
          ids <- unique(as.character(raised$ID))
          message(sprintf("[gNATSGO] SDUL raised to keep DUL-LL >= 0.040 on %d layer(s) across %d point(s) (near-zero plant-available water; sandy soils): %s",
                          nrow(raised), length(ids), paste(ids, collapse = ", ")))
        }
        chunk_df$SDUL_raw <- NULL
      }
      .soil_publish_layers(chunk_df, output_dir_csv)
    }
    rm(chunk_list, chunk_results, valid_results); if (exists("chunk_df")) rm(chunk_df); gc()
  }
  if (.Platform$OS.type == "windows" && inherits(cl, "cluster")) parallel::stopCluster(cl)

  if (length(all_fails) > 0) {
    fail_df <- data.frame(
      ID        = vapply(all_fails, function(f) as.character(f$ID), character(1)),
      latitude  = vapply(all_fails, function(f) suppressWarnings(as.numeric(f$latitude)),  numeric(1)),
      longitude = vapply(all_fails, function(f) suppressWarnings(as.numeric(f$longitude)), numeric(1)),
      reason    = vapply(all_fails, function(f) as.character(f$reason), character(1)),
      stringsAsFactors = FALSE)
    # The CSV may live outside the inputs; recovery needs local outcomes.
    .soil_record_failures(output_dir_individual, fail_df)
    failure_log <- file.path(dirname(output_dir_csv),
        paste0(tools::file_path_sans_ext(basename(output_dir_csv)), "_download_failures.csv"))
    readr::write_csv(fail_df, failure_log)
    message(sprintf("[gNATSGO] %d of %d processed point(s) produced NO soil profile:", nrow(fail_df), total_points))
    cats <- sub(":.*$", "", fail_df$reason)
    tb <- sort(table(cats), decreasing = TRUE)
    for (nm in names(tb)) message(sprintf("   - %-13s %d   (%s)", paste0(nm, ":"), tb[[nm]],
        switch(nm,
          "network"     = "transient WCS/SDA/timeout -- re-run to retry these",
          "no-coverage" = "no gNATSGO map unit here (water / outside CONUS)",
          "no-soil"     = "non-soil map unit (Water, Urban, Pits, Rock) -- no horizons exist",
          "no-tabular"  = "gNATSGO mukey not in SDA (Raster Soil Survey unit)",
          "no-layers"   = "horizons present but unusable after depth filtering",
          "invalid_data" = "soil data incomplete or invalid, e.g. missing sand",
          "worker_error" = "unexpected error -- see the log, then re-run",
          "other")))
    message(sprintf("   Per-point details (ID, lat, long, reason) -> %s", failure_log))
  } else {
    message("[gNATSGO] All processed points produced a soil profile.")
  }
  message("gNATSGO Processing Complete.")
  return(TRUE)
}
