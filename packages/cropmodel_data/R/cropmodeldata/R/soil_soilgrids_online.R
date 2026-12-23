# ==============================================================================
#  SOIL HELPER: SOILGRIDS ONLINE (REST API & VRT SUPPORT)
#  Filename: soil_soilgrids_online.R
#  Description: Fetches SoilGrids 2.0 data and formats it for DSSAT (.SOL)
# ==============================================================================

# ==============================================================================
#  0. CONFIGURATION
# ==============================================================================
# soil.soilgrids_online in config.yml controls the default retrieval strategy:
#
#   use_rest_api: true   — JSON REST API (https://rest.isric.org)
#           Best for interactive/local use; one request per point; rate-limited.
#
#   use_rest_api: false  — VRT/GDAL virtual rasters (streamed from ISRIC)
#           Best for HPC / large batch jobs; avoids per-point HTTP overhead.
#
# A legacy global USE_REST_API is still honored for older pipeline scripts, but
# config.yml is the package default source of truth.

# ==============================================================================
#  1. PHYSICS & CALCULATIONS (Saxton & Rawls, 2006)
# ==============================================================================
calculate_soil_physics <- function(sand_pct, clay_pct, om_pct) {
  soil_saxton_rawls(sand_pct, clay_pct, om_pct)
}

# ==============================================================================
#  2. DSSAT .SOL FORMATTER (STRICT VALIDATION MODE)
# ==============================================================================
format_dssat_sol_file <- function(site_data, output_dir,
                                  source_name = "ISRIC SoilGrids 2.0",
                                  source_tag = NULL) {

  # 1. Validation: Ensure we actually have data
  if (nrow(site_data) == 0) stop("No soil layers found for this ID.")
  numeric_columns <- c("latitude", "longitude", "depth_bottom", "depth_center", "sand", "clay",
                       "silt", "bdod", "soc_pct", "cfvo", "SLLL", "SDUL", "SSAT", "SSKS")
  for (column in intersect(numeric_columns, names(site_data)))
    site_data[[column]] <- suppressWarnings(as.numeric(as.character(site_data[[column]])))
  depths <- site_data$depth_bottom; centers <- site_data$depth_center
  if (length(depths) > 19 || any(!is.finite(depths)) || any(depths <= 0) ||
      any(depths != floor(depths)) || anyDuplicated(depths) || any(!is.finite(centers)) ||
      any(centers < 0 | centers > depths))
    stop("Invalid soil layer depths or centers; require unique positive integer depth bottoms (at most 19)")

  # 2. Strict Check for Critical Missing Values (Sand, Clay, BD, OrgC)
  # DSSAT cannot run if these are NA. We abort this specific file if found.
  critical_vars <- c("sand", "clay", "bdod", "soc_pct")
  if (any(!is.finite(as.matrix(site_data[, critical_vars])))) {
    missing <- unlist(lapply(critical_vars, function(col) { depths <- site_data$depth_bottom[!is.finite(site_data[[col]])]; if (length(depths)) paste0(col, " at ", depths, " cm") else character() }))
    stop("Critical soil physical data contains missing attributes: ", paste(missing, collapse = ", "))
  }

  optional_field <- function(value) {
    if (!length(value) || !is.finite(value) || value == -99) "  -99" else sprintf("%5.1f", value)
  }
  if (any(site_data$bdod <= 0 | site_data$bdod > 3) || any(as.matrix(site_data[, c("sand", "clay", "soc_pct")]) < 0) ||
      any(as.matrix(site_data[, c("sand", "clay", "soc_pct")]) > 100))
    stop("Invalid required soil physical attributes; source no-data must remain missing")
  hydraulic <- as.matrix(site_data[, c("SLLL", "SDUL", "SSAT")])
  if (any(!is.finite(hydraulic)) || any(hydraulic[, 1] < 0 | hydraulic[, 1] >= hydraulic[, 2] |
      hydraulic[, 2] >= hydraulic[, 3] | hydraulic[, 3] > 1))
    stop("Invalid or missing soil hydraulic limits; regenerate from usable source data")

  soil_id <- as.character(site_data$ID[1])
  if(!dir.exists(output_dir)) dir.create(output_dir, recursive = TRUE)
  destination <- file.path(output_dir, paste0(soil_id, ".SOL"))
  filename <- tempfile(".soil-", tmpdir = output_dir)
  on.exit(unlink(filename), add = TRUE)

  # --- Header Writing ---
  if (is.null(source_tag))
    source_tag <- ifelse("VRT" %in% names(site_data), "VRT", "REST API")
  cat(sprintf("*SOILS: %s\n", source_name), file = filename)
  cat(sprintf("! Source: %s (%s)\n\n", source_name, source_tag),
      file = filename, append = TRUE)
  
  cat(sprintf("*%-10s  SOILGRIDS     %9.3f %9.3f\n",
              substr(soil_id, 1, 10), site_data$latitude[1], site_data$longitude[1]),
      file = filename, append = TRUE)
  
  cat("@SITE        COUNTRY          LAT     LONG SCS FAMILY\n", file = filename, append = TRUE)
  cat(sprintf(" %-11s %-11s %8.3f %8.3f \n",
              substr(soil_id, 1, 11), "World", site_data$latitude[1], site_data$longitude[1]),
      file = filename, append = TRUE)
  
  cat("@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE\n", file = filename, append = TRUE)
  cat("    BN   .13     6    .6    73     1     1 IB001 IB001 IB001\n", file = filename, append = TRUE)
  
  cat("@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC\n",
      file = filename, append = TRUE)
  
  # --- Layer Iteration ---
  site_data <- site_data %>% dplyr::arrange(depth_bottom)
  
  for(i in 1:nrow(site_data)) {
    layer <- site_data[i, ]
    
    # Root Growth Factor
    srgf <- 1.0 * exp(-0.02 * layer$depth_center)
    if (srgf < 0.02) srgf <- 0
    
    # Hydraulic Conductivity: prefer a measured/source SSKS (cm/h) when the
    # caller supplies one (e.g. HiHydroSoil); else fall back to the texture-based
    # Saxton-Rawls estimate. Because we validated NAs above, the fallback is safe.
    measured_ssks <- if ("SSKS" %in% names(layer)) layer$SSKS else NA_real_
    if (!is.na(measured_ssks) && measured_ssks > 0) {
      ssks <- measured_ssks
    } else {
      ssks <- 60.96 * (10^(0.0126*layer$sand - 0.0064*layer$clay - 0.6))
    }
    if(ssks > 999) ssks <- 999
    
    # Physics check (Ensure physics calc didn't produce NA)
    if(any(is.na(c(layer$SLLL, layer$SDUL, layer$SSAT)))) {
      stop(sprintf("Derived Soil Physics (LL, DUL, SAT) failed for layer %d", i))
    }
    
    cat(sprintf("%6d   -99 %5.3f %5.3f %5.3f %5.2f %5.1f %5.2f %5.2f %5.1f %s %s   -99   -99   -99   -99   -99\n",
                as.integer(layer$depth_bottom),
                layer$SLLL,
                layer$SDUL,
                layer$SSAT,
                srgf,
                ssks,
                layer$bdod,
                layer$soc_pct,
                layer$clay,
                optional_field(layer$silt),
                optional_field(layer$cfvo)
    ), file = filename, append = TRUE)
  }
  cat("\n", file = filename, append = TRUE)
  issue <- soil_file_issue(filename)
  if (!is.null(issue)) stop(issue)
  if (!file.rename(filename, destination)) stop("Soil publication failed")
  soil_write_hydraulic_provenance(site_data, destination, source_name)
}

# ==============================================================================
#  3. INTERNAL: REST API WORKER (WITH ROBUST RETRY LOGIC)
# ==============================================================================
fetch_soilgrids_rest <- function(lat, lon) {
  
  url <- .cropmodeldata_config_get(
    "soil.soilgrids_online.rest_url",
    "https://rest.isric.org/soilgrids/v2.0/properties/query"
  )
  
  # Flatten parameter list for httr
  base_params <- list(lat = lat, lon = lon, value = "mean")
  props <- c("clay", "sand", "silt", "soc", "bdod", "cfvo")
  depths <- c("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")
  
  query_params <- base_params
  for(p in props) query_params <- append(query_params, list(property = p))
  for(d in depths) query_params <- append(query_params, list(depth = d))
  
  # --- RETRY CONFIGURATION ---
  max_retries <- as.integer(.cropmodeldata_config_number(
    "soil.soilgrids_online.rest_max_retries", 5
  ))
  base_wait_time <- .cropmodeldata_config_number(
    "soil.soilgrids_online.rest_base_wait_seconds", 2
  )
  polite_delay <- .cropmodeldata_config_number(
    "soil.soilgrids_online.rest_polite_delay_seconds", 1
  )
  
  result <- NULL
  
  for(attempt in 1:max_retries) {
    tryCatch({
      
      # Standard polite delay before request
      if (polite_delay > 0) Sys.sleep(polite_delay)
      
      response <- httr::GET(url, query = query_params)
      status <- httr::status_code(response)
      
      # SUCCESS CASE
      if (status == 200) {
        content_json <- jsonlite::fromJSON(httr::content(response, "text", encoding = "UTF-8"))
        layers_data <- content_json$properties$layers
        
        if(!is.null(layers_data) && length(layers_data) > 0) {
          
          parsed_list <- list()
          
          for(i in 1:nrow(layers_data)) {
            prop_name <- layers_data$name[i]
            depths_df <- layers_data$depths[[i]]
            
            for(j in 1:nrow(depths_df)) {
              depth_label <- depths_df$label[j]
              val <- depths_df$values$mean[j]
              ranges <- as.numeric(unlist(stringr::str_extract_all(depth_label, "\\d+")))
              
              parsed_list[[length(parsed_list)+1]] <- data.frame(
                prop = prop_name,
                depth_label = depth_label,
                depth_bottom = ranges[2],
                depth_center = (ranges[1] + ranges[2]) / 2,
                value = val
              )
            }
          }
          result <- dplyr::bind_rows(parsed_list)
          break # Exit retry loop on success
        }
        
        # RATE LIMIT CASE (429) or SERVER ERROR (503/504)
      } else if (status %in% c(429, 503, 504)) {
        wait_time <- base_wait_time * (2 ^ (attempt - 1)) # Exponential: 2, 4, 8, 16s...
        message(sprintf("Rate limit hit (Status %d). Retrying in %d seconds...", status, wait_time))
        Sys.sleep(wait_time)
        
        # FATAL ERROR CASE (404, 400, etc)
      } else {
        warning(paste("REST API Fatal Error:", status))
        break # Do not retry fatal errors
      }
      
    }, error = function(e) {
      warning(paste("REST Fetch Failed (Network/R Error):", e$message))
      # You might choose to retry here or break depending on preference
      Sys.sleep(2)
    })
  }
  
  return(result)
}

# ==============================================================================
#  4. INTERNAL: VRT WORKER
# ==============================================================================
# One background R process reads remote layers, because GDAL's timeout applies to each
# request (a layer needs many) and R cannot interrupt a running terra call. The
# process is replaced after a timeout. Mirrors _read_soilgrids_vrt_layer in Python.
.soilgrids_state <- new.env(parent = emptyenv())

.soilgrids_stop_worker <- function(kill = FALSE) {
  worker <- .soilgrids_state$worker
  .soilgrids_state$worker <- NULL
  if (is.null(worker)) return(invisible())
  if (kill) {
    tools::pskill(worker$pid)
    try(close(worker$cluster[[1]]$con), silent = TRUE)
  } else try(parallel::stopCluster(worker$cluster), silent = TRUE)
  invisible()
}

.soilgrids_start_worker <- function() {
  cluster <- parallel::makePSOCKcluster(1L)
  parallel::clusterCall(cluster, .libPaths, .libPaths())
  .soilgrids_state$worker <- list(cluster = cluster, pid = parallel::clusterCall(cluster, Sys.getpid)[[1]])
  .soilgrids_state$worker
}

.with_worker_deadline <- function(fun, args, limit) {
  worker <- .soilgrids_state$worker
  if (is.null(worker)) worker <- .soilgrids_start_worker()
  node <- worker$cluster[[1]]
  guarded <- function(fun, args) tryCatch(list(value = do.call(fun, args)),
                                          error = function(e) list(error = conditionMessage(e)))
  environment(guarded) <- baseenv()
  utils::getFromNamespace("sendCall", "parallel")(node, guarded, list(fun, args))
  if (!socketSelect(list(node$con), timeout = limit)) {
    .soilgrids_stop_worker(kill = TRUE)
    stop(structure(class = c("soilgrids_deadline", "error", "condition"), list(call = NULL, message = sprintf(paste(
      "no complete answer within %g s (soil.soilgrids_online.vrt_timeout_seconds); the server is too slow.",
      "download_soilgrids_cache() fetches a region once for offline use"), limit))))
  }
  answer <- utils::getFromNamespace("recvResult", "parallel")(node)
  if (!is.null(answer$error)) stop(answer$error, call. = FALSE)
  answer$value
}

.soilgrids_read_vrt_layer <- function(path, points) {
  # fetch_soilgrids_vrt() switches the background process on for remote layers.
  if (!isTRUE(.soilgrids_state$bounded)) return(.soilgrids_read_vrt_layer_direct(path, points))
  limit <- .cropmodeldata_config_number("soil.soilgrids_online.vrt_timeout_seconds", 300)
  direct <- .soilgrids_read_vrt_layer_direct
  environment(direct) <- globalenv()      # self-contained; needs only base and terra
  .with_worker_deadline(direct, list(path, terra::wrap(points), limit), limit)
}

.soilgrids_read_vrt_layer_direct <- function(path, points, limit = 300) {
  if (inherits(points, "PackedSpatVector")) points <- terra::unwrap(points)
  keys <- c("GDAL_HTTP_TIMEOUT", "GDAL_HTTP_CONNECTTIMEOUT", "GDAL_HTTP_MAX_RETRY", "VSI_CACHE", "CPL_VSIL_CURL_NON_CACHED",
            "GDAL_HTTP_LOW_SPEED_TIME", "GDAL_HTTP_LOW_SPEED_LIMIT")
  old <- Sys.getenv(keys, unset = NA_character_); names(old) <- keys
  on.exit(for (key in keys) {
    if (is.na(old[[key]])) Sys.unsetenv(key) else do.call(Sys.setenv, setNames(list(old[[key]]), key))
  }, add = TRUE)
  Sys.setenv(GDAL_HTTP_LOW_SPEED_TIME = "60", GDAL_HTTP_LOW_SPEED_LIMIT = "1000",
             GDAL_HTTP_TIMEOUT = as.character(max(1L, as.integer(limit))), GDAL_HTTP_CONNECTTIMEOUT = "15", GDAL_HTTP_MAX_RETRY = "0",
             VSI_CACHE = "FALSE", CPL_VSIL_CURL_NON_CACHED = path)
  read_warnings <- character()
  vals <- withCallingHandlers({
    r <- terra::rast(path)
    projected <- terra::project(points, terra::crs(r))
    as.numeric(terra::extract(r, projected, ID = FALSE)[, 1])
  }, warning = function(w) {
    read_warnings <<- c(read_warnings, conditionMessage(w))
    invokeRestart("muffleWarning")
  })
  failures <- read_warnings[grepl("HTTP|SSL|curl|failed|I/O|IReadBlock|TIFFRead|range downloading|connection|timed? out", read_warnings, ignore.case = TRUE)]
  if (length(failures)) stop("GDAL read warning: ", paste(failures, collapse = "; "))
  vals
}

fetch_soilgrids_vrt <- function(gridfile, id_col, attempts = 3L, retry_delay = 2, cache_dir = Sys.getenv("SOILGRIDS_CACHE_DIR", unset = "")) {
  if (attempts < 1 || retry_delay < 0) stop("attempts must be positive and retry_delay nonnegative")
  depths <- c("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")
  depth_centers <- c(2.5, 10, 22.5, 45, 80, 150)
  depth_bottoms <- c(5, 15, 30, 60, 100, 200)
  props <- c("clay", "sand", "silt", "soc", "bdod", "cfvo")
  required <- c("sand", "clay", "soc", "bdod")
  vrt_root <- .cropmodeldata_config_get("soil.soilgrids_online.vrt_root", "https://files.isric.org/soilgrids/latest/data/")
  points <- terra::vect(sf::st_transform(gridfile, 4326))
  ids <- as.character(gridfile[[id_col]])
  .soilgrids_state$bounded <- !nzchar(cache_dir)
  on.exit({ .soilgrids_state$bounded <- FALSE; .soilgrids_stop_worker() }, add = TRUE)
  all_data <- list()
  for (prop in props) for (i in seq_along(depths)) {
    depth <- depths[i]
    path <- if (nzchar(cache_dir)) file.path(cache_dir, prop, paste0(prop, "_", depth, "_mean.vrt")) else
      paste0("/vsicurl/", vrt_root, prop, "/", prop, "_", depth, "_mean.vrt")
    if (nzchar(cache_dir)) {
      if (!file.exists(path)) stop("Offline SoilGrids layer missing: ", path, ". Run download_soilgrids_cache first.")
      attempts <- 1L
    }
    message(sprintf("[SoilGrids] Reading %s %s: %d points; URL=%s", prop, depth, length(ids), path))
    best <- rep(NA_real_, length(ids)); clean_read <- FALSE
    for (attempt in seq_len(attempts)) {
      result <- tryCatch(.soilgrids_read_vrt_layer(path, points), error = function(e) e)
      if (!inherits(result, "error") && length(result) != length(ids))
        result <- simpleError(sprintf("Expected %d samples, received %d", length(ids), length(result)))
      if (inherits(result, "error")) {
        if (nzchar(cache_dir)) stop("Offline SoilGrids cache incomplete or unreadable: ", path, ": ", conditionMessage(result))
        detail <- paste0(class(result)[1], ": ", conditionMessage(result))
        if (inherits(result, "soilgrids_deadline")) {
          message(sprintf("[SoilGrids] %s %s: %s; URL=%s", prop, depth, detail, path))
          break                           # another attempt would only wait as long again
        }
      } else {
        clean_read <- TRUE
        best[is.finite(result)] <- result[is.finite(result)]
        detail <- sprintf("%d/%d finite samples", sum(is.finite(best)), length(ids))
        if (all(is.finite(best))) break
      }
      message(sprintf("[SoilGrids] %s %s, attempt %d/%d: %s; URL=%s", prop, depth, attempt, attempts, detail, path))
      if (attempt < attempts) Sys.sleep(retry_delay * 2^(attempt - 1))
    }
    if (!clean_read) {
      msg <- sprintf("SoilGrids layer %s %s unavailable after %d attempts: %s; URL=%s", prop, depth, attempt, detail, path)
      if (prop %in% required) stop(msg, "; required layer failed, no profiles published. Retry this task.")
      message(msg, "; optional values left missing.")
    }
    missing <- ids[!is.finite(best)]
    if (length(missing) && clean_read) message(sprintf("[SoilGrids] %s %s: %d missing samples after recovery; IDs=%s. Clean reads do not establish geographic exclusion.", prop, depth, length(missing), paste(head(missing, 10), collapse = ",")))
    all_data[[paste(prop, i, sep = "_")]] <- data.frame(ID = gridfile[[id_col]], prop = prop, depth_label = depth,
      depth_bottom = depth_bottoms[i], depth_center = depth_centers[i], value = best)
  }
  dplyr::bind_rows(all_data)
}

# ==============================================================================
#  5. MAIN PIPELINE FUNCTION (WITH ERROR LOGGING)
# ==============================================================================
process_soils_soilgrids_online <- function(gridfile, soilfile_csv_path, output_sol_dir, id_col, use_rest_api = NULL, cache_dir = Sys.getenv("SOILGRIDS_CACHE_DIR", unset = "")) {
  provider_prepare_output(output_sol_dir, "process_soils_soilgrids_online")
  
  use_rest <- if(exists("USE_REST_API", envir = globalenv())) {
    get("USE_REST_API", envir = globalenv())
  } else {
    .cropmodeldata_config_bool("soil.soilgrids_online.use_rest_api", FALSE)
  }
  if (!is.null(use_rest_api)) use_rest <- isTRUE(use_rest_api)
  if (nzchar(cache_dir)) {
    if (isTRUE(use_rest_api)) stop("Local SoilGrids cache cannot be combined with REST mode")
    use_rest <- FALSE
  }
  message(sprintf("--- Starting SoilGrids Extraction (Mode: %s) ---", if (nzchar(cache_dir)) "LOCAL" else ifelse(use_rest, "REST API", "VRT")))
  
  if (!inherits(gridfile, "sf")) stop("gridfile must be an sf object")
  
  # WGS84 Coords
  grid_wgs84 <- sf::st_transform(gridfile, 4326)
  coords <- sf::st_coordinates(grid_wgs84)
  grid_wgs84$lon_wgs84 <- coords[,1]
  grid_wgs84$lat_wgs84 <- coords[,2]
  
  full_df <- NULL
  
  # --- BRANCH: REST API (Fetch Loop) ---
  if (use_rest) {
    results_list <- list()
    n_points <- nrow(grid_wgs84)
    
    for(i in 1:n_points) {
      if(i %% 10 == 0) message(sprintf("Processed %d / %d points...", i, n_points))
      
      pid <- grid_wgs84[[id_col]][i]
      # Using the robust fetch function (ensure you updated Part 1/3 previously!)
      res <- fetch_soilgrids_rest(grid_wgs84$lat_wgs84[i], grid_wgs84$lon_wgs84[i])
      
      if(!is.null(res)) {
        res$ID <- pid
        results_list[[i]] <- res
      }
    }
    full_df <- dplyr::bind_rows(results_list)
    
  } else {
    full_df <- if (nzchar(cache_dir)) fetch_soilgrids_vrt(gridfile, id_col, cache_dir = cache_dir) else fetch_soilgrids_vrt(gridfile, id_col)
  }
  
  if(is.null(full_df) || nrow(full_df) == 0) {
    stop("No soil data extracted! Check internet connection or coordinates.")
  }
  
  # --- PROCESSING ---
  message("Restructuring and calculating soil physics...")
  full_df$value <- suppressWarnings(as.numeric(full_df$value))
  full_df$value[!is.finite(full_df$value) | full_df$value < 0] <- NA_real_
  
  wide_df <- full_df %>%
    tidyr::pivot_wider(names_from = prop, values_from = value)
  
  # Conversion & Physics
  processed_df <- wide_df %>%
    dplyr::mutate(
      clay = clay / 10,       
      sand = sand / 10,       
      silt = silt / 10,       
      soc_pct = soc / 100,    
      om_pct = soc_pct * 1.724,
      bdod = bdod / 100,      
      cfvo = cfvo / 10        
    )

  coords_df <- data.frame(
    ID = grid_wgs84[[id_col]],
    longitude = grid_wgs84$lon_wgs84,
    latitude = grid_wgs84$lat_wgs84
  )
  
  # Join Lat/Lon back
  # Note: Use inner_join so we only process points that actually retrieved data
  final_df <- dplyr::inner_join(processed_df, coords_df, by = "ID")
  
  # --- WRITE OUTPUTS (SAFE LOOP) ---
  
  # 2. Individual SOL files with Error Logging
  unique_ids <- unique(final_df$ID)
  message(sprintf("Writing %d potential .SOL files to: %s", length(unique_ids), output_sol_dir))
  
  # Initialize Log File, save in directory of individual .SOL files
  #log_file_path <- file.path(dirname(output_sol_dir), "soil_processing_errors.log")
  log_file_path <- file.path(output_sol_dir, "soil_processing_errors.log")
  cat(sprintf("Log started: %s\n", Sys.time()), file = log_file_path)
  
  success_count <- 0
  written_ids <- character()
  error_count <- 0
  
  for(uid in unique_ids) {
    site_sub <- final_df %>% dplyr::filter(ID == uid)
    
    # THE SAFE BLOCK
    tryCatch({
      if (!identical(sort(as.numeric(site_sub$depth_bottom)), c(5,15,30,60,100,200)))
        stop("Incomplete SoilGrids profile; no missing horizons are invented")
      site_sub <- soil_resolve_frame(site_sub)
      format_dssat_sol_file(site_sub, output_sol_dir)
      written_ids <- c(written_ids, as.character(uid))
      success_count <- success_count + 1
    }, error = function(e) {
      # Log the error, but DO NOT STOP the loop
      error_msg <- sprintf("ID: %s | Error: %s", uid, e$message)
      cat(paste0(error_msg, "\n"), file = log_file_path, append = TRUE)
      message(paste("SKIPPED:", error_msg))
      error_count <<- error_count + 1
    })
  }
  
  if (!length(written_ids)) stop("No complete SoilGrids profiles were published; see soil_processing_errors.log")
  mapping <- data.frame(ID = written_ids, SOIL_ID = written_ids)
  names(mapping)[1] <- id_col
  weather_atomic_write(paste(capture.output(write.csv(mapping, row.names = FALSE)), collapse = "\n"), soilfile_csv_path)
  message(sprintf("SoilGrids processing complete. Success: %d, Errors: %d", success_count, error_count))
  message(sprintf("Check %s for details on skipped points.", log_file_path))
}
