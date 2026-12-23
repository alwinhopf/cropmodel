.gridmet_calc_amp <- function(wth) {
  # DSSAT STEMP divides TAMP by two internally: write the full annual range.
  d <- data.frame(year = as.integer(format(wth$DATE, "%Y")),
                  month = as.integer(format(wth$DATE, "%m")),
                  tavg = (wth$TMAX + wth$TMIN) / 2)
  monthly <- aggregate(tavg ~ year + month, d, mean)
  annual <- aggregate(tavg ~ year, monthly, function(x) max(x) - min(x))
  mean(annual$tavg)
}

# File: weather_gridmet_serial.R
# "CHUNKED SERIAL" VERSION
# Optimized for >10,000 points. 
# Processes points in batches to prevent RAM crashes. No Parallel Cluster.

# The former address www.northwestknowledge.net/metdata/data/ now answers 404.
.gridmet_url <- function(variable, year) {
  template <- as.character(.cropmodeldata_config_get("weather.gridmet.url_template",
    "https://thredds.northwestknowledge.net/thredds/fileServer/MET/{variable}/{variable}_{year}.nc"))
  gsub("{year}", year, gsub("{variable}", variable, template, fixed = TRUE), fixed = TRUE)
}

.gridmet_valid_netcdf <- function(path, min_layers = 1) {
  if (!file.exists(path) || is.na(file.info(path)$size) || file.info(path)$size == 0) return(FALSE)
  tryCatch({
    r <- suppressWarnings(terra::rast(path))
    if (terra::nlyr(r) < min_layers) return(FALSE)
    e <- terra::ext(r)
    xy <- matrix(c((e[1] + e[2]) / 2, (e[3] + e[4]) / 2), ncol = 2)
    invisible(terra::extract(r[[1]], xy))
    TRUE
  }, error = function(e) {
    message(sprintf("  Invalid/corrupt NetCDF cache file %s: %s",
                    basename(path), conditionMessage(e)))
    FALSE
  })
}

.download_valid_netcdf <- function(url, dest, min_layers = 1) {
  if (file.exists(dest) && .gridmet_valid_netcdf(dest, min_layers)) return(TRUE)
  if (file.exists(dest)) {
    message(sprintf("  Removing corrupt cached NetCDF: %s", basename(dest)))
    unlink(dest)
  }
  tmp <- paste0(dest, ".tmp-", Sys.getpid())
  unlink(tmp)
  ok <- tryCatch({
    utils::download.file(url, tmp, mode = "wb", quiet = TRUE)
    TRUE
  }, error = function(e) {
    message("Download error: ", conditionMessage(e))
    FALSE
  })
  if (!ok || !.gridmet_valid_netcdf(tmp, min_layers)) {
    unlink(tmp)
    return(FALSE)
  }
  file.rename(tmp, dest)
}

process_weather_gridmet <- function(shapefile, start_year, end_year, output_dir, 
                                    id_col, lat_col, lon_col, n_cores, log_file, gridmet_cache_dir,
                                    chunk_size = 3000) {
  provider_prepare_output(output_dir, "process_weather_gridmet") # Added chunk_size argument
  
  message(sprintf("--- Starting GridMET Serial Download (Years: %d-%d) ---", start_year, end_year))
  
  # --- 1. Date Logic ---
  start_date <- as.Date(paste0(start_year, "-01-01"))
  latest_safe_date <- Sys.Date() - 2
  requested_end_date <- as.Date(paste0(end_year, "-12-31"))
  
  if (requested_end_date > latest_safe_date) {
    message(sprintf("NOTICE: Adjusting end date to %s (data availability limit).", latest_safe_date))
    end_date <- latest_safe_date
  } else {
    end_date <- requested_end_date
  }
  
  full_date_seq <- seq(start_date, end_date, by = "day")
  years_needed <- unique(format(full_date_seq, "%Y"))
  
  # --- 2. Setup & Download ---
  gridmet_vars <- list(TMIN = "tmmn", TMAX = "tmmx", RAIN = "pr", SRAD = "srad", WIND = "vs", RHMIN = "rmin", RHMAX = "rmax")
  
  if (!dir.exists(gridmet_cache_dir)) dir.create(gridmet_cache_dir, recursive = TRUE)
  options(timeout = 60000)
  
  downloaded_files <- list()
  for (var_name in names(gridmet_vars)) {
    var_abbrev <- gridmet_vars[[var_name]]
    downloaded_files[[var_name]] <- list()
    for (year in years_needed) {
      file_name <- paste0(var_abbrev, "_", year, ".nc")
      dest_file <- file.path(gridmet_cache_dir, file_name)
      url <- .gridmet_url(var_abbrev, year)
      
      if (!file.exists(dest_file) || !.gridmet_valid_netcdf(dest_file)) {
        message(sprintf("  Downloading/repairing GridMET cache file: %s", file_name))
        .download_valid_netcdf(url, dest_file)
      }
      if (file.exists(dest_file) && .gridmet_valid_netcdf(dest_file)) downloaded_files[[var_name]][[year]] <- dest_file
    }
  }
  
  # --- 3. PRE-CALCULATE CELL INDICES ---
  message("\n--- Calculating Grid Indices ---")
  
  ref_file <- downloaded_files[["TMIN"]][[years_needed[1]]]
  if(is.null(ref_file)) stop("Fatal: Could not find base TMIN file for spatial reference: ",
    .gridmet_url(gridmet_vars[["TMIN"]], years_needed[1]), " could not be downloaded. If the server moved, ",
    "set weather.gridmet.url_template in config.yml.")
  
  r_ref <- terra::rast(ref_file)
  
  # Ensure points are in GridMET CRS (EPSG:4326)
  if (inherits(shapefile, "sf")) {
    pts_sf <- sf::st_transform(shapefile, 4326)
  } else {
    pts_sf <- sf::st_as_sf(shapefile, coords = c(lon_col, lat_col), crs = 4326)
  }
  coords_mat <- sf::st_coordinates(pts_sf)
  
  # Extract coordinates and IDs robustly
  coords_list <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords_list$ids
  lats <- coords_list$lats
  lons <- coords_list$lons
  
  # Get the cell numbers for every point
  all_cell_ids <- terra::cellFromXY(r_ref, coords_mat)
  
  # Check for points falling outside the US grid
  valid_mask <- !is.na(all_cell_ids)
  for (pid in as.character(ids[!valid_mask]))
    record_provider_outcome(output_dir, pid, "outside_coverage", "Point outside GRIDMET grid")
  if (sum(!valid_mask) > 0) {
    message(sprintf("WARNING: %d points fall outside the GridMET coverage area. They will be skipped.", sum(!valid_mask)))
  }
  
  rm(r_ref, pts_sf)
  gc()
  
  # --- 4. CHUNKED PROCESSING LOOP ---
  total_points <- nrow(shapefile)
  num_chunks <- ceiling(total_points / chunk_size)
  
  message(sprintf("\n--- Processing %d points in %d chunks (Chunk Size: %d) ---", total_points, num_chunks, chunk_size))
  
  for (k in 1:num_chunks) {
    
    # Define Chunk Indices
    start_idx <- (k - 1) * chunk_size + 1
    end_idx <- min(k * chunk_size, total_points)
    chunk_indices <- start_idx:end_idx
    
    message(sprintf("\nProcessing Chunk %d/%d (Points %d to %d)...", k, num_chunks, start_idx, end_idx))
    
    # Identify Cell IDs for this chunk
    chunk_cell_ids <- all_cell_ids[chunk_indices]
    
    # Skip if all invalid
    if (all(is.na(chunk_cell_ids))) {
      message("Skipping chunk (all points invalid/ocean).")
      next
    }
    
    chunk_data <- list()
    
    # --- EXTRACT DATA FOR THIS CHUNK ---
    for (var_name in names(gridmet_vars)) {
      year_matrices <- list()
      file_list <- downloaded_files[[var_name]]
      sorted_years <- sort(names(file_list))
      
      for (yr in sorted_years) {
        fpath <- file_list[[yr]]
        r <- terra::rast(fpath)
        
        # KEY OPTIMIZATION: Extract only for current CHUNK of cells
        vals <- .gridmet_extract_cells(r, chunk_cell_ids)
        
        actual_dates <- .gridmet_calendar(fpath, terra::nlyr(r))
        target_dates_yr <- full_date_seq[format(full_date_seq, "%Y") == yr]
        if (anyDuplicated(actual_dates) || anyNA(match(target_dates_yr, actual_dates))) stop("Incomplete GridMET yearly calendar")
        vals <- vals[, match(target_dates_yr, actual_dates), drop = FALSE]

        year_matrices[[yr]] <- as.matrix(vals)
        rm(r, vals); gc() 
      }
      
      chunk_data[[var_name]] <- do.call(cbind, year_matrices)
      rm(year_matrices); gc()
    }
    
    if (any(vapply(chunk_data, ncol, integer(1)) != length(full_date_seq))) stop("Incomplete GridMET variable/year downloads")
    chunk_date_seq <- full_date_seq

    # --- WRITE WTH FILES (SERIAL) ---
    message("  -> Writing .WTH files...")
    
    # Standard Serial Loop
    pb <- txtProgressBar(min = 0, max = length(chunk_indices), style = 3)
    
    for (i in 1:length(chunk_indices)) {
      
      global_idx <- chunk_indices[i]
      point_id <- ids[global_idx]
      lat <- lats[global_idx]
      lon <- lons[global_idx]
      
      out_f <- file.path(output_dir, paste0(point_id, ".WTH"))
      
      # Skip if exists or invalid
      if (file.exists(out_f) || is.na(chunk_cell_ids[i])) {
        setTxtProgressBar(pb, i)
        next
      }
      
      tryCatch({
        # Grab rows for this point from the chunk matrices
        tmin_row <- chunk_data[["TMIN"]][i, ]
        tmax_row <- chunk_data[["TMAX"]][i, ]
        rain_row <- chunk_data[["RAIN"]][i, ]
        srad_row <- chunk_data[["SRAD"]][i, ]
        
        if (any(is.na(tmin_row)) || any(is.na(tmax_row))) {
          record_provider_outcome(output_dir, point_id, "no_data", "GridMET cell is masked")
          setTxtProgressBar(pb, i)
          next
        }
        
        wth_data <- data.frame(
          DATE = chunk_date_seq,
          TMIN = tmin_row - 273.15, 
          TMAX = tmax_row - 273.15,
          RAIN = rain_row,
          SRAD = srad_row * 0.0864  
        )
        
        rhmin <- chunk_data$RHMIN[i, ]; rhmax <- chunk_data$RHMAX[i, ]
        if (any(!is.finite(rhmin)) || any(!is.finite(rhmax)) || any(rhmin < 0 | rhmax > 100 | rhmin > rhmax)) stop("Invalid GridMET humidity")
        ea <- (6.1094*exp(17.625*wth_data$TMIN/(243.04+wth_data$TMIN))*rhmax/100 + 6.1094*exp(17.625*wth_data$TMAX/(243.04+wth_data$TMAX))*rhmin/100)/2
        ln <- log(ea/6.1094)
        wth_data$TDEW <- 243.04*ln/(17.625-ln)
        wth_data$RH2M <- (rhmin + rhmax)/2
        wth_data$WIND <- chunk_data$WIND[i, ]
        wth_data$YEAR <- as.integer(format(wth_data$DATE, "%Y")); wth_data$MM <- as.integer(format(wth_data$DATE, "%m"))
        wth_data$DATE <- format(wth_data$DATE, "%Y%j")
        weather_write_wth(wth_data, point_id, lat, lon, output_dir, "GridMET (RH: extrema mean; TDEW: derived)", "GMET", wndht = 10, allow_temperature_inversion = TRUE)

      }, error = function(e) {
        # Log error but continue
        write(paste("Error on point", point_id, ":", e$message), file = log_file, append = TRUE)
      })
      
      setTxtProgressBar(pb, i)
    }
    close(pb)
    
    # --- CLEANUP AFTER CHUNK ---
    rm(chunk_data)
    gc() # Force Garbage Collection
  }
  
  message(sprintf("GridMET processing complete. Output: %s", output_dir))
}

# Preserve one row per requested point: terra's `r[cells]` drops NA cells.
# Otherwise an out-of-coverage point silently assigns later cells to wrong IDs.
.gridmet_extract_cells <- function(r, cell_ids) {
  valid <- which(!is.na(cell_ids))
  if (!length(valid)) return(matrix(NA_real_, length(cell_ids), terra::nlyr(r)))
  extracted <- as.matrix(r[cell_ids[valid]])
  if (nrow(extracted) != length(valid)) stop("GRIDMET extraction changed the point count")
  values <- matrix(NA_real_, length(cell_ids), ncol(extracted))
  values[valid, ] <- extracted
  values
}

# Decode the file's coordinate, never infer dates from layer count or filename.
.gridmet_calendar <- function(path, layers) {
  nc <- ncdf4::nc_open(path)
  on.exit(ncdf4::nc_close(nc))
  name <- intersect(c("time", "day"), names(nc$dim))[1]
  if (is.na(name)) stop("GridMET file has no time/day coordinate")
  dim <- nc$dim[[name]]
  calendar <- ncdf4::ncatt_get(nc, name, "calendar")
  if (isTRUE(calendar$hasatt) && !calendar$value %in% c("standard", "gregorian", "proleptic_gregorian"))
    stop("Unsupported GridMET calendar")
  units <- dim$units
  if (!grepl("^days since [0-9]{4}-[0-9]{1,2}-[0-9]{1,2}( 00:00:00)?$", units))
    stop("Unsupported GridMET time units: ", units)
  values <- dim$vals
  if (length(values) != layers || any(!is.finite(values)) || any(values != floor(values)))
    stop("Invalid GridMET time coordinate")
  dates <- as.Date(values, origin = strsplit(sub("^days since ", "", units), " ")[[1]][1])
  if (anyNA(dates) || anyDuplicated(dates)) stop("Invalid GridMET time coordinate")
  dates
}
