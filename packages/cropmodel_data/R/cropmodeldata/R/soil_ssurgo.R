# ==============================================================================
#  SOIL HELPER: SSURGO (USDA WEB SERVICE) - SMART RESUME & MEMORY OPTIMIZED
#  Filename: soil_ssurgo.R
# ==============================================================================



# --- Wrappers for Retries ---
# Return a STRUCTURED result: list(ok, data, error). Previously these returned
# NULL on failure, discarding the actual error (network vs. server vs. bad SQL),
# which made per-point failures impossible to diagnose. Callers can now report
# the real reason a point produced no soil profile.
robust_SDA_query <- function(query, max_retries = 3, retry_delay_seconds = 5) {
  last_err <- NA_character_
  for (attempt in 1:max_retries) {
    result <- try(soilDB::SDA_query(query), silent = TRUE)
    if (!inherits(result, "try-error")) return(list(ok = TRUE, data = result, error = NA_character_))
    last_err <- trimws(as.character(result))
    Sys.sleep(retry_delay_seconds)
  }
  list(ok = FALSE, data = NULL, error = last_err)
}

robust_SDA_spatialQuery <- function(point_sf, what, max_retries = 3, retry_delay_seconds = 5) {
  last_err <- NA_character_
  for (attempt in 1:max_retries) {
    result <- try(soilDB::SDA_spatialQuery(point_sf, what = what), silent = TRUE)
    if (!inherits(result, "try-error")) return(list(ok = TRUE, data = result, error = NA_character_))
    last_err <- trimws(as.character(result))
    Sys.sleep(retry_delay_seconds)
  }
  list(ok = FALSE, data = NULL, error = last_err)
}

# --- Calculation Logic ---
soil_attribute_mean <- function(values, weights) {
  values <- suppressWarnings(as.numeric(values))
  good <- is.finite(values) & is.finite(weights) & weights > 0
  if (!any(good)) return(NA_real_)
  sum(values[good] * weights[good]) / sum(weights[good])
}

calculate_soil_properties <- function(soil_properties, top_depth, bottom_depth) {
  number <- function(field) {
    if (!field %in% names(soil_properties)) return(rep(NA_real_, nrow(soil_properties)))
    suppressWarnings(as.numeric(soil_properties[[field]]))
  }
  weight <- (pmin(number("hzdepb_r"), bottom_depth) - pmax(number("hzdept_r"), top_depth)) * number("comppct_r")
  keep <- is.finite(weight) & weight > 0
  weight <- weight[keep]
  mukey <- soil_properties$mukey[keep]
  groups <- sort(unique(mukey), method = "radix")
  average <- function(field, fun) {
    values <- number(field)[keep]
    vapply(groups, function(key) fun(values[mukey == key], weight[mukey == key]), numeric(1), USE.NAMES = FALSE)
  }
  clay <- average("claytotal_r", soil_attribute_mean)
  sand <- average("sandtotal_r", soil_attribute_mean)
  dplyr::tibble(
    mukey = groups,
    depth_range = rep(paste(top_depth, "-", bottom_depth, "cm"), length(groups)),
    clay_pct = clay,
    sand_pct = sand,
    silt_pct = 100 - clay - sand,
    om_pct = average("om_r", soil_attribute_mean),
    wfifteenbar_r = average("wfifteenbar_r", soil_retention_mean),
    wthirdbar_r = average("wthirdbar_r", soil_retention_mean),
    wtenthbar_r = average("wtenthbar_r", soil_retention_mean),
    wsatiated_r = average("wsatiated_r", soil_retention_mean),
    bulk_density = average("dbthirdbar_r", soil_attribute_mean))
}

# # --- Saxton & Rawls (2006) SSKS (cm/h) ---------------------------------------
.saxton_rawls_ssks <- function(theta_s, theta_33, theta_1500, coarse_fraction = 0, bulk_density = 1.4) {
  # bulk_density retained for API compatibility; fragments are by volume.
  soil_saxton_conductivity(theta_s, theta_33, theta_1500, coarse_fraction)
}

# --- DSSAT Formatting ---
# Errors in `expr` mean that the soil data of this point cannot be used. Any other
# error (disk, code) says nothing about the soil.
.soil_data_step <- function(expr) tryCatch(expr, error = function(e)
  stop(structure(class = c("soil_data_error", "error", "condition"), list(message = conditionMessage(e), call = NULL))))

# Failure record for a point whose processing raised `error`.
.soil_point_failure <- function(error, id, latitude, longitude) {
  category <- if (inherits(error, "soil_data_error")) "invalid_data" else "worker_error"
  list(.fail = TRUE, ID = as.character(id), latitude = latitude, longitude = longitude,
       reason = sprintf("%s: worker failed (%s)", category, conditionMessage(error)))
}

# Record failures beside the .SOL files. The spatial fallback may move a point without
# usable soil data, but never one that a service or an unexpected error stopped.
.soil_record_failures <- function(output_dir, failures) {
  for (i in seq_len(nrow(failures))) {
    retry <- grepl("^(network|worker_error):", failures$reason[i])
    record_provider_outcome(output_dir, failures$ID[i], if (retry) "retryable" else "no_data", failures$reason[i])
  }
}

format_dssat_soil_single <- function(profile_data, output_dir) {
  .soil_data_step(soil_validate_usda_profile(profile_data))
  soil_id <- as.character(profile_data$ID[1])
  filename <- file.path(output_dir, paste0(soil_id, ".SOL"))
  
  # Redundant check for safety, though main loop handles this now
  if (is.null(soil_file_issue(filename))) { return() }
  
  destination <- filename
  filename <- tempfile(".soil-", tmpdir = output_dir)
  on.exit(unlink(filename), add = TRUE)
  cat("*SOILS: USA SSURGO Soil Profiles\n", file = filename)
  cat("! Generated from SSURGO database\n\n", file = filename, append = TRUE)
  
  profile_depth <- max(as.numeric(sub(".*-", "", sub("cm", "", profile_data$depth_range))))
  cat(sprintf("*%-10s  %-11s %-5s %5.0f %s\n",
              soil_id, "SSURGO", "-99", profile_depth, "SSURGO profile"),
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
      
      coalesce_bd <- ifelse(is.na(layer$bulk_density) | layer$bulk_density <= 0, 1.4, layer$bulk_density)
      cat(paste0(sprintf("%s   -99 %s %s %s  1.00%s %5.2f %5.2f %5.1f %5.1f   -99   -99   -99   -99   -99   -99\n",
                         depth_format, slll, sdul, ssat, ssks_str,
                         coalesce_bd, layer$om_pct/1.724, layer$clay_pct, layer$silt_pct),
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

# Attach batched SDA answers to the one-row frames in `rows`: three queries
# instead of three per point. A single point keeps the plain per-point queries.
.ssurgo_prefetch <- function(rows, lat_col, long_col, cl = NULL) {
  if (length(rows) < 2L) return(rows)
  coordinate <- function(column) vapply(rows, function(row) as.numeric(row[[column]]), numeric(1))
  found <- .sda_point_mukeys(coordinate(lat_col), coordinate(long_col), robust_SDA_query, cl)
  tables <- .sda_mapunit_tables(unlist(found), robust_SDA_query, cl)
  Map(function(row, mukeys) {
    attr(row, "prefetched") <- .sda_point_answers(mukeys, tables)
    row
  }, rows, found)
}

# --- Main Processing Function for SSURGO (Optimized) ---
process_soils_ssurgo <- function(grid_points, output_dir_csv, output_dir_individual, n_cores,
                                 id_col, lat_col, long_col, format_sql_func) {
  provider_prepare_output(output_dir_individual, "process_soils_ssurgo")
  
  message("Starting SSURGO Processing (Smart Resume Mode)...")

  if (missing(format_sql_func) || is.null(format_sql_func) || !is.function(format_sql_func)) {
    format_sql_func <- function(vec) {
      vals <- unique(stats::na.omit(as.character(vec)))
      if (length(vals) == 0) return("('')")
      paste0("('", paste(gsub("'", "''", vals), collapse = "','"), "')")
    }
  }

  dir.create(output_dir_individual, recursive = TRUE, showWarnings = FALSE)

  n_cores <- as.integer(n_cores)
  if (is.na(n_cores) || n_cores < 1) {
    stop("n_cores must be a positive integer.")
  }
  
  # --- 1. FILTER: Identify Missing Points BEFORE Loop ---
  # Convert sf to standard dataframe to avoid geometry overhead during filtering
  grid_df <- grid_points %>% 
    sf::st_drop_geometry() %>% 
    as.data.frame()
  
  # Ensure coords are present in dataframe
  if(!lat_col %in% names(grid_df)) grid_df[[lat_col]] <- sf::st_coordinates(grid_points)[,2]
  if(!long_col %in% names(grid_df)) grid_df[[long_col]] <- sf::st_coordinates(grid_points)[,1]
  
  # Get list of existing SOL files (Fast Directory Scan)
  if(dir.exists(output_dir_individual)) {
    existing_files <- tools::file_path_sans_ext(list.files(output_dir_individual, pattern = "\\.SOL$"))
    
    # Identify which points are NOT in existing files
    # Force character conversion to ensure accurate matching
    existing_files <- existing_files[vapply(existing_files, function(uid)
      is.null(soil_file_issue(file.path(output_dir_individual, paste0(uid, ".SOL")))), logical(1))]
    missing_mask <- ! (as.character(grid_df[[id_col]]) %in% existing_files)
    
    points_to_process <- grid_df[missing_mask, ]
    
    n_total <- nrow(grid_df)
    n_process <- nrow(points_to_process)
    n_skip <- n_total - n_process
    
    message(sprintf("Resume Check: Found %d existing profiles. Processing %d remaining points.", n_skip, n_process))
    
    if (n_process == 0) {
      message("All soil profiles already exist. Skipping SSURGO processing.")
      return(TRUE)
    }
    
  } else {
    # First run, process everything
    points_to_process <- grid_df
    message(sprintf("First Run: Processing all %d points.", nrow(points_to_process)))
  }
  
  # --- Worker Function ---
  # Returns the per-layer results data.frame on SUCCESS, or a tagged failure
  # record list(.fail=TRUE, ID, latitude, longitude, reason) on FAILURE. The
  # reason is prefixed with a category ("network:", "no-coverage:", "no-soil:",
  # "no-layers:") so the main process can tally and log exactly why each point
  # produced no .SOL -- instead of the old silent return(NULL).
  process_point <- function(point_data_row) {
    ID   <- as.character(point_data_row[[id_col]])
    LATv <- point_data_row[[lat_col]]
    LONv <- point_data_row[[long_col]]
    fail <- function(reason) list(.fail = TRUE, ID = ID,
                                  latitude = LATv, longitude = LONv, reason = reason)

    # 1. Spatial query -> map unit key(s), unless the block prefetch answered it
    pre <- attr(point_data_row, "prefetched")
    mukeys <- pre$mukeys
    muname <- NA_character_
    if (is.null(mukeys)) {
      # Reconstruct sf object for spatial query (WGS84; earlier steps reprojected)
      point_sf <- sf::st_as_sf(point_data_row, coords = c(long_col, lat_col), crs = 4326)
      sp <- robust_SDA_spatialQuery(point_sf, what = 'mukey')
      if (!isTRUE(sp$ok))
        return(fail(sprintf("network: SDA spatial query failed after retries (%s)",
                            if (is.na(sp$error)) "no detail" else sp$error)))
      mukeys <- if ("mukey" %in% names(sp$data)) sp$data$mukey
      if ("muname" %in% names(sp$data))
        muname <- paste(unique(stats::na.omit(sp$data$muname)), collapse = "; ")
    }
    if (length(mukeys) == 0 || all(is.na(mukeys)))
      return(fail("no-coverage: no SSURGO map unit at this location (outside surveyed area / offshore)"))

    # 2. Bedrock depth (200 cm when SDA has no bedrock recorded)
    bq <- .sda_mapunit_rows(pre$bedrock, .sda_bedrock_sql, format_sql_func(mukeys))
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

    # Define Layers
    all_layers <- list("0-5cm"=c(0,5), "5-20cm"=c(5,20), "20-35cm"=c(20,35),
                       "35-50cm"=c(35,50), "50-65cm"=c(50,65), "65-80cm"=c(65,80),
                       "80-95cm"=c(80,95), "95-110cm"=c(95,110), "110-125cm"=c(110,125),
                       "125-140cm"=c(125,140), "140-155cm"=c(140,155), "155-170cm"=c(155,170),
                       "170-185cm"=c(170,185), "185-200cm"=c(185,200))

    valid_layers <- all_layers[sapply(all_layers, function(x) x[1] < bedrock_depth)]
    if(length(valid_layers) > 0) {
      last <- length(valid_layers)
      if(valid_layers[[last]][2] > bedrock_depth) valid_layers[[last]][2] <- bedrock_depth
      names(valid_layers)[last] <- paste0(valid_layers[[last]][1], "-", valid_layers[[last]][2], "cm")
    } else {
      valid_layers <- list()
      valid_layers[[paste0("0-", bedrock_depth, "cm")]] <- c(0, bedrock_depth)
    }

    # 3. Horizon properties
    pq <- .sda_mapunit_rows(pre$horizons, .sda_horizon_sql, format_sql_func(mukeys))
    if (!isTRUE(pq$ok))
      return(fail(sprintf("network: soil-properties query failed after retries (%s)",
                          if (is.na(pq$error)) "no detail" else pq$error)))
    props <- as.data.frame(pq$data)
    if (nrow(props) == 0) {
      if (is.na(muname)) muname <- .sda_mapunit_label(pre$names, format_sql_func(mukeys))
      return(fail(sprintf("no-soil: map unit has no soil horizons%s -- typically Water / Urban / Pits / Rock outcrop (mukey %s)",
                          if (!is.na(muname) && nzchar(muname)) sprintf(" [%s]", muname) else "",
                          paste(mukeys, collapse = ","))))
    }

    # Calc Props per Layer
    results_list <- lapply(names(valid_layers), function(layer_name) {
      d <- valid_layers[[layer_name]]
      cp <- calculate_soil_properties(props, d[1], d[2])
      if(nrow(cp) > 0) cp$depth_range <- layer_name
      return(cp)
    })
    results_list <- results_list[sapply(results_list, function(x) !is.null(x) && nrow(x) > 0)]

    if (length(results_list) == 0) {
      if (is.na(muname)) muname <- .sda_mapunit_label(pre$names, format_sql_func(mukeys))
      return(fail(sprintf("no-layers: horizon data present but no usable layers after depth filtering (bedrock %s cm; muname %s)",
                          bedrock_depth, if (!is.na(muname)) muname else "NA")))
    }

    results_df <- do.call(rbind, results_list)
    # Add derived DSSAT physics
    results_df <- results_df %>% dplyr::mutate(
      ID=ID, longitude=point_data_row[[long_col]], latitude=point_data_row[[lat_col]],
      bedrock_depth_cm=bedrock_depth,
      hydraulic = NULL
    )
    results_df <- .soil_data_step(soil_usda_hydraulics(results_df))

    # WRITE .SOL FILE IMMEDIATELY
    format_dssat_soil_single(results_df, output_dir_individual)
    return(results_df)
  }

  # As in Python, a point that raises an error is logged and the run carries on.
  process_point_wrapper <- function(point_data_row) tryCatch(
    process_point(point_data_row),
    error = function(e) .soil_point_failure(e, point_data_row[[id_col]], point_data_row[[lat_col]], point_data_row[[long_col]]))
  
  # --- CHUNK SETUP ---
  total_points <- nrow(points_to_process)
  CHUNK_SIZE <- 10000 # Smaller chunk size for better resume granularity
  num_chunks <- ceiling(total_points / CHUNK_SIZE)
  
  message(sprintf("Processing batch of %d points in %d chunks...", total_points, num_chunks))
  
  # --- 1. SETUP CLUSTER (Done ONCE, outside the loop) ---
  if (.Platform$OS.type == "windows" && n_cores > 1) {
    message(sprintf("Initializing cluster with %d cores...", n_cores))
    cl <- parallel::makeCluster(n_cores)
    # Safety net: release the cluster even if processing errors out before the
    # explicit stopCluster() later. try() keeps it harmless on the normal path.
    on.exit(try(parallel::stopCluster(cl), silent = TRUE), add = TRUE)
    parallel::clusterEvalQ(cl, { library(soilDB); library(sf); library(dplyr); library(tidyr) })
    helper_env <- parent.env(environment())
    if (!isNamespace(helper_env)) {
      helper_names <- ls(helper_env, all.names = TRUE)
      helper_names <- helper_names[vapply(helper_names, function(nm) is.function(get(nm, envir=helper_env)), logical(1))]
      parallel::clusterExport(cl, helper_names, envir=helper_env)
    }
    parallel::clusterExport(cl, varlist=c("process_point_wrapper", ".saxton_rawls_ssks", "robust_SDA_query", 
                                "robust_SDA_spatialQuery", "calculate_soil_properties", "soil_attribute_mean", "soil_validate_usda_profile",
                                "format_dssat_soil_single", "output_dir_individual", 
                                "id_col", "lat_col", "long_col", "format_sql_func"), 
                  envir = environment())
  } else if (.soil_use_fork(n_cores)) {
    cl <- n_cores 
  } else {
    # Avoid fork after native GIS/network libraries initialize on macOS.
    # Keep single-core runs in-process so local mocks and lightweight tests do
    # not fall through to live SDA requests in a worker process.
    cl <- NULL
  }
  
  # --- 2. CHUNKED LOOP ---
  all_fails <- list()  # accumulates per-point failure records across chunks
  for (i in 1:num_chunks) {
    start_idx <- (i - 1) * CHUNK_SIZE + 1
    end_idx <- min(i * CHUNK_SIZE, total_points)

    message(sprintf("  > Chunk %d/%d (Points %d - %d)", i, num_chunks, start_idx, end_idx))

    chunk_data <- points_to_process[start_idx:end_idx, ]
    chunk_list <- split(chunk_data, seq(nrow(chunk_data)))

    # Run Parallel on Chunk, with the SDA answers of each block fetched in batches
    chunk_results <- list()
    for (block in .sda_blocks(chunk_list, .sda_points_per_block)) {
      block <- .ssurgo_prefetch(block, lat_col, long_col, cl)
      chunk_results <- c(chunk_results, .soil_each_point(block, process_point_wrapper, cl, function(row)
        .soil_point_failure(simpleError(.soil_worker_ended), row[[id_col]], row[[lat_col]], row[[long_col]])))
    }

    # Separate tagged failure records from successful per-layer data frames.
    is_fail <- function(x) is.list(x) && isTRUE(x[[".fail"]])
    all_fails     <- c(all_fails, Filter(is_fail, chunk_results))
    valid_results <- Filter(function(x) !is.null(x) && !is_fail(x), chunk_results)

    if(length(valid_results) > 0) {
      chunk_df <- dplyr::bind_rows(valid_results)

      # Surface wilting-point clamps (Saxton-Rawls artifact on sandy soils) in the
      # run log instead of applying them silently, then drop the helper column.
      if ("SLLL_raw" %in% names(chunk_df)) {
        clamped <- chunk_df[!is.na(chunk_df$SLLL_raw) & chunk_df$SLLL_raw < 0.02, ]
        if (nrow(clamped) > 0) {
          ids <- unique(as.character(clamped$ID))
          message(sprintf("[SSURGO] SLLL floored to 0.020 on %d layer(s) across %d point(s) (negative/low Saxton-Rawls wilting point; sandy soils): %s",
                          nrow(clamped), length(ids), paste(ids, collapse = ", ")))
        }
        chunk_df$SLLL_raw <- NULL
      }

      # Surface field-capacity raises (minimum available-water enforcement) too.
      if ("SDUL_raw" %in% names(chunk_df)) {
        raised <- chunk_df[!is.na(chunk_df$SDUL_raw) & (chunk_df$SDUL - chunk_df$SDUL_raw) > 1e-9, ]
        if (nrow(raised) > 0) {
          ids <- unique(as.character(raised$ID))
          message(sprintf("[SSURGO] SDUL raised to keep DUL-LL >= 0.040 on %d layer(s) across %d point(s) (near-zero plant-available water; sandy soils): %s",
                          nrow(raised), length(ids), paste(ids, collapse = ", ")))
        }
        chunk_df$SDUL_raw <- NULL
      }

      # Write to CSV (Append Mode)
      .soil_publish_layers(chunk_df, output_dir_csv)
    }

    # --- CRITICAL: CLEAR MEMORY ---
    rm(chunk_list, chunk_results, valid_results)
    if(exists("chunk_df")) rm(chunk_df)
    gc()
  }

  # --- 3. CLEANUP ---
  if (.Platform$OS.type == "windows" && !is.null(cl)) {
    parallel::stopCluster(cl)
  }

  # --- 4. FAILURE REPORT ---
  # Explain, per point, IF and WHY no soil profile was produced -- written next to
  # the soil CSV so missing .SOL files are auditable instead of silent.
  if (length(all_fails) > 0) {
    fail_df <- data.frame(
      ID        = vapply(all_fails, function(f) as.character(f$ID), character(1)),
      latitude  = vapply(all_fails, function(f) suppressWarnings(as.numeric(f$latitude)),  numeric(1)),
      longitude = vapply(all_fails, function(f) suppressWarnings(as.numeric(f$longitude)), numeric(1)),
      reason    = vapply(all_fails, function(f) as.character(f$reason), character(1)),
      stringsAsFactors = FALSE
    )
    .soil_record_failures(output_dir_individual, fail_df)
    failure_log <- file.path(dirname(output_dir_csv),
        paste0(tools::file_path_sans_ext(basename(output_dir_csv)), "_download_failures.csv"))
    readr::write_csv(fail_df, failure_log)

    message(sprintf("[SSURGO] %d of %d processed point(s) produced NO soil profile:",
                    nrow(fail_df), total_points))
    cats <- sub(":.*$", "", fail_df$reason)
    tb <- sort(table(cats), decreasing = TRUE)
    for (nm in names(tb)) message(sprintf("   - %-13s %d   (%s)", paste0(nm, ":"), tb[[nm]],
        switch(nm,
          "network"     = "transient SDA/server/timeout -- re-run to retry these",
          "no-coverage" = "no SSURGO map unit here (outside survey area / offshore)",
          "no-soil"     = "non-soil map unit (Water, Urban, Pits, Rock) -- no horizons exist",
          "no-layers"   = "horizons present but unusable after depth filtering",
          "invalid_data" = "soil data incomplete or invalid, e.g. missing sand",
          "worker_error" = "unexpected error -- see the log, then re-run",
          "other")))
    message(sprintf("   Per-point details (ID, lat, long, reason) -> %s", failure_log))
  } else {
    message("[SSURGO] All processed points produced a soil profile.")
  }

  message("SSURGO Processing Complete.")
  return(TRUE)
}

soil_validate_usda_profile <- function(profile) {
  required <- c("clay_pct", "silt_pct", "om_pct", "bulk_density", "SLLL", "SDUL", "SSAT")
  vals <- as.data.frame(lapply(profile[, required, drop = FALSE], function(x) suppressWarnings(as.numeric(x))))
  if (!nrow(vals) || any(!is.finite(as.matrix(vals)))) stop("Missing required USDA soil attributes; profile not published")
  if (any(vals$clay_pct < 0 | vals$silt_pct < 0 | vals$clay_pct + vals$silt_pct > 100 | vals$om_pct < 0 | vals$bulk_density <= 0 | vals$SLLL < 0 | vals$SLLL >= vals$SDUL | vals$SDUL >= vals$SSAT | vals$SSAT > 1)) stop("Invalid USDA soil attributes; profile not published")
}
