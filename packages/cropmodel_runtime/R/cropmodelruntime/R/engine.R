#' cropmodelruntime R interface
#'
#' Canonical gridded crop modeling engine for DSSAT.
#'
#' @import sf
#' @import dplyr
#' @import tidyr
#' @import stringr
#' @import lubridate
#' @import foreach
#' @import doParallel
#' @import pbapply
#' @rawNamespace import(DSSAT, except = write_wth)
#' @import readr
#' @name cropmodelruntime
NULL

# Column constants
LAT_COLUMN <- "LAT"
LONG_COLUMN <- "LONG"
POINT_ID_COLUMN <- "ID"
MASTER_ROW_COLUMN <- "MROW"
MASTER_COL_COLUMN <- "MCOL"
MASTER_SPACING_COLUMN <- "MSPACE_M"

append_utf8 <- function(path, text) {
  con <- file(path, open = "a", encoding = "UTF-8")
  on.exit(close(con), add = TRUE)
  writeLines(text, con = con)
}

write_sequence_phase_file <- function(source_file, target_file, treatment, phase) {
  lines <- readLines(source_file, warn = FALSE, encoding = "UTF-8")
  out <- character()
  in_treatments <- FALSE
  matched <- FALSE

  for (line in lines) {
    if (startsWith(line, "*TREATMENTS")) {
      in_treatments <- TRUE
      out <- c(out, line)
      next
    }
    if (in_treatments && startsWith(line, "*")) {
      in_treatments <- FALSE
      if (!length(out) || nzchar(tail(out, 1))) out <- c(out, "")
      out <- c(out, line)
      next
    }
    if (in_treatments && grepl("^\\s*[0-9]+\\s+[0-9]+\\s+", line)) {
      vals <- suppressWarnings(scan(text = line, what = integer(), nmax = 2, quiet = TRUE))
      if (length(vals) >= 2 && vals[1] == treatment && vals[2] == phase) {
        tail_text <- sub("^\\s*[0-9]+\\s+[0-9]+\\s+[0-9]+\\s+[0-9]+\\s+", "", line)
        out <- c(out, paste0(" 1 1 1 0 ", tail_text))
        matched <- TRUE
      }
      next
    }
    out <- c(out, line)
  }

  if (!matched) {
    stop(sprintf("No sequence treatment row found for treatment=%d, phase=%d",
                 treatment, phase), call. = FALSE)
  }
  writeLines(out, target_file, useBytes = TRUE)
  invisible(target_file)
}

resolve_point_filex <- function(ID, template_file_name, template_file_path,
                                point_dir = ".") {
  extension <- tools::file_ext(template_file_name)
  if (!nzchar(extension)) {
    stop("template_file_name must include a DSSAT FileX extension", call. = FALSE)
  }

  point_file <- paste0(ID, ".", extension)
  point_path <- file.path(point_dir, point_file)
  if (file.exists(point_path)) return(point_file)

  prepared_template <- file.path(point_dir, basename(template_file_name))
  source_path <- if (file.exists(prepared_template)) {
    prepared_template
  } else if (file.exists(template_file_path)) {
    template_file_path
  } else {
    stop(sprintf("Template file not found: %s", template_file_path), call. = FALSE)
  }

  if (!file.copy(source_path, point_path, overwrite = TRUE)) {
    stop(sprintf("Failed to create point-specific FileX: %s", point_path),
         call. = FALSE)
  }
  point_file
}

#' Create a regular grid of points inside boundary_shape
#'
#' @export
create_grid_points <- function(boundary_shape, spacing_meters, output_path,
                               grid_boundary_selection = "centre_inside", grid_crs = "EPSG:6933") {
  if (identical(grid_boundary_selection,"cell_intersection")) {
    return(create_master_grid_points(boundary_shape,spacing_meters,output_path,
      grid_crs=grid_crs,grid_boundary_selection=grid_boundary_selection))
  }
  if (!identical(grid_boundary_selection,"centre_inside")) stop("grid_boundary_selection must be centre_inside or cell_intersection")
  if (!is.numeric(spacing_meters) || length(spacing_meters) != 1L ||
      is.na(spacing_meters) || spacing_meters <= 0) {
    stop("spacing_meters must be a positive distance in metres", call. = FALSE)
  }
  if (!nrow(boundary_shape) || is.na(sf::st_crs(boundary_shape))) {
    stop("boundary_shape must be non-empty and have a defined CRS", call. = FALSE)
  }
  ll <- sf::st_transform(boundary_shape, 4326)
  bb <- sf::st_bbox(ll)
  if ((bb$xmax - bb$xmin) <= 12 && (bb$ymax - bb$ymin) <= 20) {
    center <- sf::st_coordinates(sf::st_centroid(sf::st_union(ll)))[1, ]
    zone <- max(1L, min(60L, floor((center[1] + 180) / 6) + 1L))
    metric_epsg <- if (center[2] >= 0) 32600L + zone else 32700L + zone
  } else {
    metric_epsg <- 6933L
  }
  boundary_projected <- sf::st_transform(boundary_shape, metric_epsg)
  bbox <- sf::st_bbox(boundary_projected)
  x_coords <- seq(floor(bbox$xmin), ceiling(bbox$xmax), by = spacing_meters)
  y_coords <- seq(floor(bbox$ymin), ceiling(bbox$ymax), by = spacing_meters)
  full_grid_df <- expand.grid(X = x_coords, Y = y_coords)
  grid_points_projected <- sf::st_as_sf(full_grid_df, coords = c("X", "Y"), crs = metric_epsg)
  points_in_boundary_projected <- sf::st_filter(
    grid_points_projected, boundary_projected, .predicate = sf::st_intersects
  )
  
  if (nrow(points_in_boundary_projected) == 0) stop("STEP 0 FAILED: No grid points created.")
  
  points_with_coords <- sf::st_transform(points_in_boundary_projected, 4326) %>%
    dplyr::mutate(!!LAT_COLUMN := round(sf::st_coordinates(.)[,2], 6),
                  !!LONG_COLUMN := round(sf::st_coordinates(.)[,1], 6),
                  !!POINT_ID_COLUMN := sprintf("%08d", dplyr::row_number()))
  
  sf::st_write(points_with_coords, output_path, append = FALSE, delete_layer = TRUE, quiet = TRUE)
  return(points_with_coords)
}

#' Create a persistent origin-anchored master point lattice
#'
#' @export
create_master_grid_points <- function(boundary_shape, spacing_meters, output_path,
                                      grid_crs = "EPSG:6933",
                                      origin_x = 0, origin_y = 0,
                                      chunk_rows = 256L,
                                      grid_boundary_selection = "centre_inside",
                                      coverage_spacing_m = NULL) {
  if (!grid_boundary_selection %in% c("centre_inside","cell_intersection")) stop("grid_boundary_selection must be centre_inside or cell_intersection")
  coverage <- if(is.null(coverage_spacing_m)) spacing_meters else as.numeric(coverage_spacing_m)
  if(length(coverage)!=1L || !is.finite(coverage) || coverage < spacing_meters) stop("coverage_spacing_m must be finite and at least the master spacing")
  if (!is.numeric(spacing_meters) || length(spacing_meters) != 1L ||
      is.na(spacing_meters) || spacing_meters <= 0) {
    stop("spacing_meters must be a positive distance in metres", call. = FALSE)
  }
  if (!nrow(boundary_shape) || is.na(sf::st_crs(boundary_shape))) {
    stop("boundary_shape must be non-empty and have a defined CRS", call. = FALSE)
  }
  if (!is.finite(origin_x) || !is.finite(origin_y)) {
    stop("master-grid origin coordinates must be finite", call. = FALSE)
  }
  if (is.na(chunk_rows) || as.integer(chunk_rows) < 1L) {
    stop("chunk_rows must be a positive integer", call. = FALSE)
  }
  boundary_projected <- tryCatch(
    sf::st_transform(boundary_shape, grid_crs),
    error = function(e) stop(sprintf(
      "Could not project boundary to master_grid_crs='%s': %s", grid_crs, e$message
    ), call. = FALSE)
  )
  bbox <- sf::st_bbox(boundary_projected)
  if(grid_boundary_selection == "cell_intersection") {
    unit <- sf::st_crs(boundary_projected)$units_gdal
    if(isTRUE(sf::st_is_longlat(boundary_projected)) || !unit %in% c("metre","meter","metres","meters","m")) stop("cell_intersection requires a projected CRS in metres")
    bbox <- bbox+c(-coverage/2,-coverage/2,coverage/2,coverage/2)
  }
  col_min <- ceiling((bbox$xmin - origin_x) / spacing_meters)
  col_max <- floor((bbox$xmax - origin_x) / spacing_meters)
  row_min <- ceiling((bbox$ymin - origin_y) / spacing_meters)
  row_max <- floor((bbox$ymax - origin_y) / spacing_meters)
  if (col_min > col_max || row_min > row_max) {
    stop("STEP 0 FAILED: Boundary contains no master-grid lattice nodes.", call. = FALSE)
  }

  cols <- seq.int(col_min, col_max)
  rows <- seq.int(row_min, row_max)
  boundary_union <- sf::st_union(boundary_projected)
  chunks <- vector("list", ceiling(length(rows) / as.integer(chunk_rows)))
  chunk_index <- 0L
  for (start in seq.int(1L, length(rows), by = as.integer(chunk_rows))) {
    row_block <- rows[start:min(length(rows), start + as.integer(chunk_rows) - 1L)]
    lattice <- expand.grid(MROW = row_block, MCOL = cols)
    lattice <- lattice[order(lattice$MROW, lattice$MCOL), , drop = FALSE]
    lattice$X <- origin_x + lattice$MCOL * spacing_meters
    lattice$Y <- origin_y + lattice$MROW * spacing_meters
    lattice$MSPACE_M <- as.integer(round(spacing_meters))
    candidates <- sf::st_as_sf(lattice, coords = c("X", "Y"), crs = grid_crs)
    if(grid_boundary_selection == "cell_intersection") {
      half<-coverage/2;xy<-sf::st_coordinates(candidates)
      keep<-lengths(sf::st_intersects(candidates,boundary_union))>0L
      outside<-which(!keep)
      squares<-sf::st_sfc(lapply(outside,function(i) sf::st_polygon(list(rbind(
        xy[i,]+c(-half,-half),xy[i,]+c(half,-half),xy[i,]+c(half,half),xy[i,]+c(-half,half),xy[i,]+c(-half,-half))))),crs=sf::st_crs(candidates))
      keep[outside]<-vapply(seq_along(squares),function(i) sum(as.numeric(sf::st_area(suppressWarnings(sf::st_intersection(squares[i],boundary_union)))))>0,logical(1))
    } else keep <- lengths(sf::st_intersects(candidates, boundary_union)) > 0L
    if (any(keep)) {
      chunk_index <- chunk_index + 1L
      chunks[[chunk_index]] <- candidates[keep, ]
    }
  }
  chunks <- chunks[seq_len(chunk_index)]
  inside <- if (length(chunks)) do.call(rbind, chunks) else candidates[FALSE, ]
  if (!nrow(inside)) {
    stop("STEP 0 FAILED: No master-grid points created inside boundary.", call. = FALSE)
  }
  inside <- inside[order(inside$MROW, inside$MCOL), ]
  inside[[POINT_ID_COLUMN]] <- sprintf("%08d", seq_len(nrow(inside)))
  if(grid_boundary_selection == "cell_intersection") {
    inside$BND_MODE<-grid_boundary_selection;inside$COVER_M<-coverage
    code<-sf::st_crs(grid_crs)$epsg
    inside$GRID_CRS<-if(!is.na(code)) paste0("EPSG:",code) else sf::st_crs(grid_crs)$wkt
  }
  inside <- sf::st_transform(inside, 4326)
  xy <- sf::st_coordinates(inside)
  inside[[LAT_COLUMN]] <- round(xy[, 2], 6)
  inside[[LONG_COLUMN]] <- round(xy[, 1], 6)
  dir.create(dirname(output_path), recursive = TRUE, showWarnings = FALSE)
  sf::st_write(inside, output_path, append = FALSE, delete_layer = TRUE, quiet = TRUE)
  inside
}

#' Derive an exact nested point subset from a master lattice
#'
#' @export
derive_nested_grid_points <- function(master_grid, target_spacing_meters,
                                      output_path, master_spacing_meters = NULL,
                                      phase_row = 0L, phase_col = 0L,
                                      grid_boundary_selection = "centre_inside", boundary_shape = NULL) {
  if(!grid_boundary_selection %in% c("centre_inside","cell_intersection")) stop("grid_boundary_selection must be centre_inside or cell_intersection")
  required <- c(MASTER_ROW_COLUMN, MASTER_COL_COLUMN, POINT_ID_COLUMN)
  missing <- setdiff(required, names(master_grid))
  if (length(missing)) {
    stop("Master grid is missing required columns: ", paste(missing, collapse = ", "),
         call. = FALSE)
  }
  if (!nrow(master_grid) || is.na(sf::st_crs(master_grid))) {
    stop("master_grid must be non-empty and have a defined CRS", call. = FALSE)
  }
  if (is.null(master_spacing_meters)) {
    if (!(MASTER_SPACING_COLUMN %in% names(master_grid))) {
      stop("master_spacing_meters is required when MSPACE_M is absent", call. = FALSE)
    }
    spacings <- unique(as.numeric(master_grid[[MASTER_SPACING_COLUMN]]))
    spacings <- spacings[is.finite(spacings)]
    if (length(spacings) != 1L) {
      stop("Master grid must contain exactly one MSPACE_M value", call. = FALSE)
    }
    master_spacing_meters <- spacings[[1]]
  }
  master_spacing_meters <- as.numeric(master_spacing_meters)
  target_spacing_meters <- as.numeric(target_spacing_meters)
  if (!is.finite(master_spacing_meters) || !is.finite(target_spacing_meters) ||
      master_spacing_meters <= 0 || target_spacing_meters <= 0) {
    stop("master and target spacing must be positive", call. = FALSE)
  }
  ratio <- target_spacing_meters / master_spacing_meters
  factor <- as.integer(round(ratio))
  if (factor < 1L || abs(ratio - factor) > 1e-9) {
    stop(sprintf(
      "target spacing (%g m) must be an integer multiple of master spacing (%g m)",
      target_spacing_meters, master_spacing_meters
    ), call. = FALSE)
  }
  rows <- as.integer(master_grid[[MASTER_ROW_COLUMN]])
  cols <- as.integer(master_grid[[MASTER_COL_COLUMN]])
  keep <- ((rows - as.integer(phase_row)) %% factor == 0L) &
          ((cols - as.integer(phase_col)) %% factor == 0L)
  derived <- master_grid[keep, ]
  if(grid_boundary_selection == "cell_intersection") {
    if(is.null(boundary_shape) || !nrow(boundary_shape) || is.na(sf::st_crs(boundary_shape))) stop("cell_intersection derivation requires boundary_shape")
    if(!all(c("BND_MODE","COVER_M","GRID_CRS") %in% names(master_grid))) stop("Regenerate master grid with cell_intersection and sufficient coverage_spacing_m")
    if(!all(master_grid$BND_MODE=="cell_intersection") || !all(master_grid$COVER_M>=target_spacing_meters) || length(unique(master_grid$GRID_CRS))!=1L) stop("Master grid boundary mode/coverage is incompatible; regenerate it")
    metric<-sf::st_transform(derived,master_grid$GRID_CRS[1])
    domain<-sf::st_union(sf::st_transform(boundary_shape,sf::st_crs(metric)))
    xy<-round(sf::st_coordinates(metric),6);half<-target_spacing_meters/2
    positive<-lengths(sf::st_intersects(metric,domain))>0L
    outside<-which(!positive)
    squares<-sf::st_sfc(lapply(outside,function(i) sf::st_polygon(list(rbind(
      xy[i,]+c(-half,-half),xy[i,]+c(half,-half),xy[i,]+c(half,half),xy[i,]+c(-half,half),xy[i,]+c(-half,-half))))),crs=sf::st_crs(metric))
    positive[outside]<-vapply(seq_along(squares),function(i) sum(as.numeric(sf::st_area(suppressWarnings(sf::st_intersection(squares[i],domain)))))>0,logical(1))
    derived<-derived[positive,]
  } else if("BND_MODE" %in% names(master_grid) && any(master_grid$BND_MODE=="cell_intersection")) stop("Intersection masters require cell_intersection derivation; regenerate a centre_inside master")
  if (!nrow(derived)) {
    stop(sprintf(
      "No nested points selected at %g m; check the master-grid phase/origin.",
      target_spacing_meters
    ), call. = FALSE)
  }
  derived$SAMP_M <- as.integer(round(target_spacing_meters))
  derived$NEST_F <- factor
  derived <- derived[order(derived[[MASTER_ROW_COLUMN]], derived[[MASTER_COL_COLUMN]]), ]
  dir.create(dirname(output_path), recursive = TRUE, showWarnings = FALSE)
  sf::st_write(derived, output_path, append = FALSE, delete_layer = TRUE, quiet = TRUE)
  derived
}

#' Load an existing point shapefile and standardize it to the pipeline schema
#'
#' @export
load_existing_points <- function(input_path, output_path,
                                 id_col = "ID",
                                 lat_col = "LAT",
                                 lon_col = "LONG") {
  if (!file.exists(input_path)) stop(sprintf("Existing point shapefile not found at: %s", input_path))
  stem <- tools::file_path_sans_ext(input_path)
  sidecars <- paste0(stem, c(".cells.gpkg", ".sampling.json"))
  sampled <- any(file.exists(sidecars))
  if (sampled && !all(file.exists(sidecars))) stop("Sampling points require both cell support and sampling provenance")
  pts <- sf::st_read(input_path, quiet = TRUE)
  if (sampled) {
    ids <- if (id_col %in% names(pts)) as.character(pts[[id_col]]) else character()
    if (length(ids) != nrow(pts) || anyNA(ids) || anyDuplicated(ids) ||
        !all(grepl("^[0-9]{8}$", ids)) || !all(sf::st_geometry_type(pts) == "POINT"))
      stop("Sampling IDs/geometries must be preserved, not regenerated")
  }
  if (is.na(sf::st_crs(pts))) stop("Input spatial data must have a defined CRS", call. = FALSE)
  
  gtype <- unique(as.character(sf::st_geometry_type(pts)))
  if (any(gtype == "MULTIPOINT")) {
    pts <- suppressWarnings(sf::st_cast(pts, "POINT"))
    gtype <- unique(as.character(sf::st_geometry_type(pts)))
  }
  if (!all(gtype == "POINT")) {
    message(sprintf("Existing shapefile geometry is [%s]; converting to interior points.", paste(gtype, collapse = ", ")))
    pts <- sf::st_point_on_surface(pts)
  }
  
  pts_ll <- sf::st_transform(pts, 4326)
  coords <- sf::st_coordinates(pts_ll)
  pts_ll[[lat_col]] <- round(coords[, 2], 6)
  pts_ll[[lon_col]] <- round(coords[, 1], 6)
  
  if (!(id_col %in% names(pts_ll))) {
    pts_ll[[id_col]] <- sprintf("%08d", seq_len(nrow(pts_ll)))
  } else {
    ids <- .point_id_strings(pts_ll[[id_col]])
    bad <- is.na(ids) | ids == "" | duplicated(ids)
    if (any(bad)) {
      message("ID column exists but has NA/blank/duplicates; regenerating sequential IDs.")
      new_ids <- sprintf("%08d", seq_len(nrow(pts_ll)))
    } else if (all(grepl("^\\d{1,8}$", ids)) && !anyDuplicated(as.integer(ids))) {
      new_ids <- sprintf("%08d", as.integer(ids))
    } else {
      # Includes IDs such as "1" and "01" that zero padding would merge.
      new_ids <- sprintf("%08d", match(ids, unique(ids)))
    }
    # Keep user-supplied identifiers so results can be joined back to the
    # source fields after IDs are padded, remapped or regenerated.
    if (!("ORIG_ID" %in% names(pts_ll)) && !identical(new_ids, ids)) {
      pts_ll[["ORIG_ID"]] <- ids
    }
    pts_ll[[id_col]] <- new_ids
  }
  
  dir.create(dirname(output_path), recursive = TRUE, showWarnings = FALSE)
  sf::st_write(pts_ll, output_path, append = FALSE, delete_layer = TRUE, quiet = TRUE)
  if (sampled) {
    targets <- paste0(tools::file_path_sans_ext(output_path), c(".cells.gpkg", ".sampling.json"))
    for (i in seq_along(sidecars)) if (normalizePath(sidecars[i], mustWork=FALSE) != normalizePath(targets[i], mustWork=FALSE)) {
      if (!file.copy(sidecars[i], targets[i], overwrite=TRUE)) stop("Failed to copy sampling support")
    }
  }
  return(pts_ll)
}

#' Extend a .WTH file to target_end_year by repeating a historic reference block
#'

# User point IDs as text; integral numbers are written without a decimal or
# exponent (105.0 -> "105", 1e5 -> "100000"), matching the Python loader.
.point_id_strings <- function(values) {
  if (is.factor(values)) values <- as.character(values)
  if (is.numeric(values)) {
    out <- rep(NA_character_, length(values))
    finite <- is.finite(values)
    integral <- finite & values == round(values)
    out[integral] <- sprintf("%.0f", values[integral])
    out[finite & !integral] <- as.character(values[finite & !integral])
    return(out)
  }
  out <- trimws(as.character(values))
  out[out %in% c("", "NA", "NaN", "nan", "None", "<NA>")] <- NA_character_
  out
}

#' @export
extend_weather_repeat_single_ignore_partial <- function(f,
                                                        ref_start_year,
                                                        ref_end_year,
                                                        target_end_year,
                                                        verbose = TRUE) {
  lines <- readLines(f, warn = FALSE, encoding = "UTF-8")
  # Daily rows follow the column header that names the date. Searching for the
  # first digit alone would pick up a station row whose INSI code is numeric.
  header_at <- grep("^\\s*@\\s*(DATE|YRDOY|YEAR)\\b", lines)
  header_at <- if (length(header_at)) header_at[1] else 0L
  numeric_rows <- grep("^\\s*[0-9]+", lines)
  data_start_idx <- numeric_rows[numeric_rows > header_at][1]
  if (is.na(data_start_idx)) return(NULL)
  header_lines <- lines[1:(data_start_idx - 1)]
  data_lines_raw <- lines[data_start_idx:length(lines)]
  
  data_lines_clean <- gsub("NA", " -99.0 ", data_lines_raw, fixed = TRUE)
  data_lines_clean <- gsub("NaN", " -99.0 ", data_lines_clean, fixed = TRUE)
  d <- tryCatch({
    read.table(text = data_lines_clean, header = FALSE, fill = TRUE,
               colClasses = "numeric", na.strings = c("-99", "-99.0", "-99.00"))
  }, error = function(e) {
    if (verbose) message("Failed to read file: ", f, " : ", conditionMessage(e))
    return(NULL)
  })
  if (is.null(d) || nrow(d) == 0) return(NULL)
  
  sample_date <- as.integer(d[1,1])
  if (nchar(as.character(sample_date)) <= 5) {
    year_format <- "YYDDD"
    get_year_from_code <- function(x) { yy <- floor(x / 1000); ifelse(yy < 80, 2000 + yy, 1900 + yy) }
    make_date_code <- function(y, doy) as.integer(sprintf("%05d", (y %% 100) * 1000 + doy))
    date_width_fmt <- "%05d"
  } else {
    year_format <- "YYYYDDD"
    get_year_from_code <- function(x) floor(x / 1000)
    make_date_code <- function(y, doy) as.integer(sprintf("%07d", y * 1000 + doy))
    date_width_fmt <- "%07d"
  }
  
  is_leap <- function(yr) (yr %% 4 == 0 & yr %% 100 != 0) | (yr %% 400 == 0)
  
  raw_dates <- as.integer(d[,1])
  years_present <- get_year_from_code(raw_dates)
  doys_present  <- raw_dates %% 1000
  d$YEAR <- years_present
  d$DOY  <- doys_present

  if (ref_end_year < ref_start_year) {
    stop("ref_end_year must be greater than or equal to ref_start_year", call. = FALSE)
  }
  
  years_unique <- sort(unique(d$YEAR))
  complete_years <- c()
  for (yr in years_unique) {
    expected_days <- if (is_leap(yr)) 366 else 365
    actual_doys <- d$DOY[d$YEAR == yr & !is.na(d$DOY)]
    if (length(actual_doys) == expected_days &&
        !anyDuplicated(actual_doys) &&
        identical(sort(as.integer(actual_doys)), seq_len(expected_days))) {
      complete_years <- c(complete_years, yr)
    }
  }

  eligible <- complete_years[complete_years >= ref_start_year & complete_years <= ref_end_year]
  if (length(eligible) == 0L) {
    stop(sprintf("No complete, duplicate-free reference year in %d-%d: %s",
                 ref_start_year, ref_end_year, f), call. = FALSE)
  }
  chosen_ref_year <- max(eligible)
  last_full_year <- max(complete_years)
  # Ignore a trailing partial year instead of retaining it ahead of repeated data.
  d_trunc <- d[d$YEAR <= last_full_year, , drop = FALSE]
  
  canonical_colnames <- names(d_trunc)
  canonical_body_colnames <- setdiff(canonical_colnames, c("YEAR", "DOY"))
  canonical_ncol <- length(canonical_body_colnames)
  
  coerce_block_to_canonical <- function(block_df, src_name = "<block>") {
    if ("YEAR" %in% names(block_df)) block_df$YEAR <- NULL
    if ("DOY"  %in% names(block_df)) block_df$DOY  <- NULL
    
    if (ncol(block_df) < canonical_ncol) {
      n_missing <- canonical_ncol - ncol(block_df)
      filler <- as.data.frame(matrix(-99.0, nrow = nrow(block_df), ncol = n_missing))
      names_existing <- names(block_df)
      missing_names <- canonical_body_colnames[(length(names_existing) + 1):canonical_ncol]
      names(filler) <- missing_names
      out <- cbind(block_df, filler)
      names(out) <- canonical_body_colnames
      return(out)
    } else if (ncol(block_df) > canonical_ncol) {
      out <- block_df[, seq_len(canonical_ncol), drop = FALSE]
      names(out) <- canonical_body_colnames
      return(out)
    } else {
      out <- block_df
      names(out) <- canonical_body_colnames
      return(out)
    }
  }
  
  ref_block <- d[d$YEAR == chosen_ref_year, , drop = FALSE]
  
  ref_block_body <- coerce_block_to_canonical(ref_block, src_name = "ref_block")
  base_df <- d_trunc[, canonical_body_colnames, drop = FALSE]
  base_df <- coerce_block_to_canonical(base_df, src_name = "base_df")
  
  if (last_full_year >= target_end_year) {
    final_df <- base_df
  } else {
    years_to_add <- seq(last_full_year + 1, target_end_year)
    
    ref_DOY <- as.integer(ref_block[,1]) %% 1000
    ref_year_in_block <- get_year_from_code(as.integer(ref_block[1,1]))
    ref_dates_vec <- as.Date(paste0(ref_year_in_block, "-01-01")) + (ref_DOY - 1)
    ref_mmdd <- format(ref_dates_vec, "%m-%d")
    ref_vals_allcols <- ref_block_body
    
    added_list <- list()
    for (tgt_year in years_to_add) {
      tgt_expected_days <- if (is_leap(tgt_year)) 366 else 365
      tgt_dates <- as.Date(paste0(tgt_year, "-01-01")) + (0:(tgt_expected_days - 1))
      tgt_mmdd <- format(tgt_dates, "%m-%d")
      
      idx_rows <- integer(length(tgt_mmdd))
      for (i in seq_along(tgt_mmdd)) {
        mm <- tgt_mmdd[i]
        candidates <- which(ref_mmdd == mm)
        if (length(candidates) > 0) {
          idx_rows[i] <- candidates[1]
        } else if (mm == "02-29") {
          c2 <- which(ref_mmdd == "02-28")
          if (length(c2) == 0L) stop("Reference year lacks February 28", call. = FALSE)
          idx_rows[i] <- c2[1]
        } else {
          stop(sprintf("Complete reference year unexpectedly lacks calendar day %s", mm), call. = FALSE)
        }
      }
      
      temp_out <- ref_vals_allcols[idx_rows, , drop = FALSE]
      temp_out <- coerce_block_to_canonical(temp_out, src_name = paste0("temp_out_", tgt_year))
      
      new_date_codes <- vapply(1:tgt_expected_days, function(doy) make_date_code(tgt_year, doy), integer(1))
      temp_out[, 1] <- as.integer(new_date_codes)
      
      temp_out[is.na(temp_out)] <- -99.0
      added_list[[length(added_list) + 1]] <- temp_out
    }
    
    final_df <- rbind(base_df, do.call(rbind, added_list))
  }
  
  final_df[,1] <- as.integer(final_df[,1])
  date_col_str <- sprintf(date_width_fmt, as.integer(final_df[,1]))
  if (ncol(final_df) >= 2) {
    val_cols_list <- lapply(final_df[, -1, drop = FALSE], function(col) {
      col[is.na(col)] <- -99.0
      sprintf("%6.1f", as.numeric(col))
    })
    formatted_body <- do.call(paste, c(list(date_col_str), val_cols_list, list(sep = "")))
  } else {
    formatted_body <- date_col_str
  }
  
  partial <- tempfile(pattern = paste0(basename(f), "."), tmpdir = dirname(f), fileext = ".partial")
  on.exit(if (file.exists(partial)) unlink(partial), add = TRUE)
  writeLines(c(header_lines, formatted_body), con = partial, useBytes = TRUE)
  if (!file.rename(partial, f)) {
    stop(sprintf("Could not atomically replace weather file: %s", f), call. = FALSE)
  }
  return(TRUE)
}

safe_write_lines <- function(text, path, max_attempts = 5, delay_sec = 1) {
  if (isTRUE(nzchar(Sys.readlink(path), keepNA = TRUE))) {
    unlink(path)
  }
  for (attempt in seq_len(max_attempts)) {
    ok <- tryCatch({
      con <- file(path, open = "w", encoding = "UTF-8")
      writeLines(text, con = con)
      close(con)
      TRUE
    }, error = function(e) {
      if (attempt == max_attempts) {
        stop(sprintf("Failed to write to %s after %d attempts: %s", path, max_attempts, conditionMessage(e)), call. = FALSE)
      }
      Sys.sleep(delay_sec)
      FALSE
    })
    if (ok) break
  }
  invisible(path)
}

#' Write a DSSAT batch file for experiment-mode treatment runs
#'
#' Mirrors Python `write_dssbatch`. The FileX value intentionally starts in
#' column 1; a leading blank can crash DSSAT's Fortran substring logic.
#'
#' @export
write_dssbatch <- function(experiment_file, trtno_list,
                           batch_path, run_mode = "experiment") {
  mode_tag <- if (identical(run_mode, "experiment")) "EXPERIMENT" else "SEQUENCE"
  header <- c(
    sprintf("$BATCH(%s)", mode_tag),
    "!",
    "@ FILEX                                                                                        TRTNO RP SQ OP CO"
  )
  fname <- basename(experiment_file)
  if (nchar(fname, type = "bytes") > 92L || !identical(iconv(fname, to = "ASCII"), fname) || grepl("[\r\n]", fname)) {
    stop("DSSAT FileX basename must be ASCII and at most 92 characters", call. = FALSE)
  }
  trt_vec <- as.integer(unlist(trtno_list, use.names = FALSE))
  lines <- vapply(trt_vec, function(trt) {
    sprintf("%-93s%6d  1  0  1  0", fname, trt)
  }, character(1))

  safe_write_lines(c(header, lines), batch_path)
}

#' Write a DSSAT batch file for sequence-mode runs
#'
#' @export
write_dssbatch_sequence <- function(experiment_file, trt,
                                    seq_start, seq_end,
                                    batch_path) {
  fname <- basename(experiment_file)
  if (nchar(fname, type = "bytes") > 92L || !identical(iconv(fname, to = "ASCII"), fname) || grepl("[\r\n]", fname)) {
    stop("DSSAT FileX basename must be ASCII and at most 92 characters", call. = FALSE)
  }
  if (seq_end < seq_start) stop("seq_end must be >= seq_start", call. = FALSE)
  header <- c(
    "$BATCH(SEQUENCE)",
    "!",
    "@ FILEX                                                                                        TRTNO RP SQ OP CO"
  )
  # Column layout is load-bearing in SEQUENCE mode. CSM.for reads the treatment
  # fields from CHARTEST(93:113) with FORMAT(3(1X,I6)): cols 94-99 = TRTNO,
  # 101-106 = RP, 108-113 = ROTNO/SQ. The SQ (rotation) field MUST land in
  # 108-113; otherwise sequence mode mis-reads the rotation and aborts with
  # libgfortran IOSTAT 5010 (read overflow) while parsing the FileX. FileX still
  # starts in column 1 (a leading blank breaks CSM's substring math).
  #   <92 FileX> SP <TRTNO i6> SP <RP i6> SP <SQ i6> SP <OP i6> SP <CO i6>
  lines <- vapply(seq.int(seq_start, seq_end), function(sq) {
    sprintf("%-92s %6d %6d %6d %6d %6d", fname, as.integer(trt), 1L,
            as.integer(sq), 1L, 0L)
  }, character(1))

  safe_write_lines(c(header, lines), batch_path)
}

#' Normalize a treatment selection into an ordered, deduplicated integer vector.
#'
#' Mirrors the Python `_normalize_treatment_list`. Accepts either a contiguous
#' `treatment_start`..`treatment_end` range or an explicit (possibly
#' non-contiguous) `treatment_list`. The legacy `treatments` argument is
#' deprecated and may not be combined with `treatment_list`.
#'
#' @export
normalize_treatment_list <- function(treatment_start, treatment_end,
                                     treatment_list = NULL,
                                     treatments = NULL) {
  has_list <- !is.null(treatment_list) && length(treatment_list) > 0
  has_legacy <- !is.null(treatments) && length(treatments) > 0
  if (has_list && has_legacy) {
    stop("Use only one explicit treatment selector: 'treatment_list'. ",
         "The legacy 'treatments' argument is ambiguous and is ignored by new configs.",
         call. = FALSE)
  }
  if (has_legacy) {
    warning("'treatments' is deprecated; use 'treatment_list' for explicit treatment IDs.",
            call. = FALSE)
    treatment_list <- treatments
    has_list <- TRUE
  }
  if (has_list) {
    raw <- suppressWarnings(as.numeric(unlist(treatment_list, use.names = FALSE)))
    if (any(!is.finite(raw)) || any(raw != floor(raw))) {
      stop("Treatment IDs must be finite integers.", call. = FALSE)
    }
    trt_vec <- as.integer(raw)
  } else {
    raw_start <- suppressWarnings(as.numeric(treatment_start)[1])
    raw_end <- suppressWarnings(as.numeric(treatment_end)[1])
    if (!is.finite(raw_start) || !is.finite(raw_end) ||
        raw_start != floor(raw_start) || raw_end != floor(raw_end)) {
      stop("treatment_start and treatment_end must be valid integers.", call. = FALSE)
    }
    start <- as.integer(raw_start); end <- as.integer(raw_end)
    if (end < start) {
      stop(sprintf("treatment_end (%d) must be >= treatment_start (%d).", end, start),
           call. = FALSE)
    }
    trt_vec <- seq.int(start, end)
  }
  trt_vec <- unique(trt_vec[!is.na(trt_vec)])
  if (!length(trt_vec)) {
    stop("No valid treatments selected. Set treatment_start/treatment_end or treatment_list.",
         call. = FALSE)
  }
  if (any(trt_vec < 1L)) {
    stop("Treatment IDs must be positive integers.", call. = FALSE)
  }
  trt_vec
}

#' Run DSSAT with captured stdout/stderr and fail-loud exit handling
#'
#' Mirrors Python `run_dssat`. `model` is optional for DSSAT builds that expect
#' calls such as `dscsm048 CRGRO048 B DSSBatch.V48`. `dssat_root` is the
#' installation folder. The Rust version (`dssat-csm`) uses it for Genotype,
#' StandardData, Soil and Weather; the Fortran version takes these folders from
#' its DSSATPRO file.
#'
#' @export
run_dssat <- function(run_dir, exe, run_mode_flag = "A", filex = "",
                      model = NULL, timeout = 0, dssat_root = NULL) {
  arg <- if (run_mode_flag %in% c("B", "Q", "N", "S")) {
    "DSSBatch.V48"
  } else if (!is.null(filex) && nzchar(filex)) {
    filex
  } else {
    "DSSBatch.V48"
  }

  exe_path <- NULL
  if (requireNamespace("cropmodeldata", quietly = TRUE) &&
      exists("find_dssat", asNamespace("cropmodeldata"), mode = "function")) {
    exe_path <- cropmodeldata::find_dssat(exe)
  }
  if (is.null(exe_path)) {
    if (nzchar(as.character(exe)[1])) {
      if (grepl("[/\\\\]", exe) && file.exists(exe)) {
        exe_path <- normalizePath(exe, winslash = "/", mustWork = FALSE)
      } else {
        cand <- Sys.which(exe)
        if (nzchar(cand) && file.exists(cand)) {
          exe_path <- normalizePath(cand, winslash = "/", mustWork = FALSE)
        }
      }
    }
    if (is.null(exe_path)) {
      env_val <- Sys.getenv("DSSAT_EXE", unset = "")
      if (nzchar(env_val) && file.exists(env_val)) {
        exe_path <- normalizePath(env_val, winslash = "/", mustWork = FALSE)
      }
    }
  }
  if (is.null(exe_path) || !file.exists(exe_path)) {
    stop(sprintf("DSSAT executable not found: %s", exe), call. = FALSE)
  }

  args <- c(run_mode_flag, arg)
  if (!is.null(model) && nzchar(as.character(model))) {
    args <- c(as.character(model), run_mode_flag, arg)
  }

  old_wd <- getwd()
  setwd(run_dir)
  on.exit(setwd(old_wd), add = TRUE)

  environment <- if (is.null(dssat_root)) character() else cropmodeldata::dssat_environment(dssat_root)
  if (length(environment)) {
    old_root <- Sys.getenv("DSSAT_ROOT", unset = NA)
    on.exit(if (is.na(old_root)) Sys.unsetenv("DSSAT_ROOT") else Sys.setenv(DSSAT_ROOT = old_root), add = TRUE)
    do.call(Sys.setenv, as.list(environment))
  }

  out_file <- sprintf("dssat_%s_stdout_stderr.log", run_mode_flag)
  output <- tryCatch(
    withCallingHandlers(
      system2(exe_path, args = args, stdout = TRUE, stderr = TRUE, timeout = timeout),
      warning = function(w) invokeRestart("muffleWarning")
    ),
    error = function(e) structure(conditionMessage(e), status = 1L)
  )
  status <- attr(output, "status")
  if (is.null(status)) status <- 0L
  if (length(output)) {
    try(append_utf8(out_file, paste(output, collapse = "\n")), silent = TRUE)
  }
  if (!identical(as.integer(status), 0L)) {
    tail_msg <- if (length(output)) paste(tail(output, 12), collapse = " | ") else "<no stdout/stderr captured>"
    hint <- NULL
    if (requireNamespace("cropmodeldata", quietly = TRUE) &&
        exists("dssat_path_issue", asNamespace("cropmodeldata"), mode = "function")) {
      hint <- cropmodeldata::dssat_path_issue(exe_path, getwd())
    }
    stop(sprintf("DSSAT exited with status %s in mode %s using %s. Log: %s. Tail: %s",
                 status, run_mode_flag, arg, file.path(run_dir, out_file), tail_msg),
         if (!is.null(hint)) paste0(". Possible cause: ", hint),
         call. = FALSE)
  }
  invisible(output)
}

#' Run DSSAT Simulation for a single point (R Implementation)
#'
#' @export
run_simulation <- function(ID,
                           dssat_run_dir,
                           crop_extension,
                           template_file_name,
                           template_file_path,
                           run_mode,
                           treatment_start,
                           treatment_end,
                           sequence_start,
                           sequence_end,
                           weather_start_year,
                           weather_end_year,
                           dssat_exe_path,
                           cleanup_run_folders = FALSE,
                           points_df = NULL,
                           treatment_list = NULL,
                           treatments = NULL,
                           timeout = 0,
                           dssat_root = NULL) {
  old_dssat_option <- getOption("DSSAT.CSM")
  options(DSSAT.CSM = dssat_exe_path)
  on.exit(options(DSSAT.CSM = old_dssat_option), add = TRUE)

  point_dir <- file.path(dssat_run_dir, ID)
  if (!dir.exists(point_dir)) dir.create(point_dir, recursive = TRUE)
  
  orig_wd <- getwd()
  tryCatch({ setwd(point_dir) }, error = function(e) return(NULL))
  on.exit(setwd(orig_wd), add = TRUE)

  # Per-point error log. message() from parLapply workers is NEVER shown in the
  # parent console, so a failing point would otherwise vanish silently (no
  # results_<ID>.csv, no error). Writing into the point folder survives worker
  # isolation and gives a durable breadcrumb to diagnose from.
  log_run_error <- function(msg) {
    line <- sprintf("[%s] ID %s: %s", format(Sys.time()), ID, msg)
    try(append_utf8("_run_error.log", line), silent = TRUE)
    message(line)  # still emit for interactive / sequential runs
  }

  # Invalidate completion before setup; a failed rerun must not look successful.
  result_path <- paste0("results_", ID, ".csv")
  if (file.exists(result_path) && !file.remove(result_path)) {
    stop("Could not invalidate prior result: ", result_path)
  }
  trt_vec <- normalize_treatment_list(treatment_start, treatment_end, treatment_list, treatments)

  experiment_file <- resolve_point_filex(
    ID, template_file_name, template_file_path, point_dir = "."
  )
  
  results_template <- data.frame(
    point_id = character(), run_number = numeric(), treatment = numeric(), crop_code = character(),
    latitude = numeric(), longitude = numeric(), weather_station_id = character(), soil_profile_id = character(),
    dssat_file_id = character(), dssat_description = character(), planting_date = numeric(), emergence_date = numeric(),
    anthesis_date = numeric(), maturity_date = numeric(), harvest_date = numeric(),
    year_planting = integer(), year_harvest = numeric(), top_weight_kg_ha = numeric(),
    final_grain_kg_ha = numeric(), pod_weight_kg_ha = numeric(), seed_weight_kg = numeric(),
    harvest_index = numeric(), maximum_lai = numeric(), removed_residue_kg_ha = numeric(),
    soil_organic_carbon_start_kg_C_ha = numeric(), soil_organic_carbon_end_kg_C_ha = numeric(),
    soil_organic_carbon_delta_kg_C_ha = numeric(), final_irrigation_applications_count = numeric(),
    final_irrigation_amount_mm = numeric(), inorganic_n_applied_count = numeric(),
    inorganic_n_applied_kg_ha = numeric(), nitrate_leaching_kg_ha = numeric(),
    cumulative_net_co2_emissions_kg_CO2_ha = numeric(), dssat_co2em_kg_C_ha = numeric(),
    output_metric_schema = integer(), flux_period_basis = character(),
    soc_delta_period_basis = character(), cumulative_n2o_emissions_kg_N_ha = numeric(),
    stringsAsFactors = FALSE
  )
  results <- results_template
  
  coerce_dssat_csv <- function(d) {
    if (is.null(d) || nrow(d) == 0) return(d)
    text_cols <- c("CR", "MODEL", "EXNAME", "TNAM", "FNAM", "WSTA", "SOIL_ID")
    num_cols <- setdiff(names(d), text_cols)
    for (col in num_cols) {
      col_s <- trimws(as.character(d[[col]]))
      is_overflow <- grepl("^\\*+$", col_s)
      vals <- d[[col]]
      if (any(is_overflow)) vals[is_overflow] <- NA
      coerced <- suppressWarnings(as.numeric(vals))
      if (any(!is.na(coerced)) || any(is_overflow) || all(is.na(d[[col]]))) {
        coerced[!is.na(coerced) & abs(coerced - -99.0) < 1e-6] <- NA
        d[[col]] <- coerced
      }
    }
    for (c in intersect(text_cols, names(d))) d[[c]] <- trimws(as.character(d[[c]]))
    d
  }

  read_supp_file <- function(fname) {
    if (!file.exists(fname)) return(NULL)
    d <- tryCatch({
      lines <- readLines(fname, n = 1, warn = FALSE)
      if (length(lines) == 0 || !nzchar(lines[1])) return(NULL)
      hdr <- trimws(strsplit(lines[1], ",")[[1]])
      text_cols <- c("CR", "MODEL", "EXNAME", "TNAM", "FNAM", "WSTA", "SOIL_ID")
      ct <- list()
      for (tc in intersect(text_cols, hdr)) ct[[tc]] <- readr::col_character()
      col_spec <- do.call(readr::cols, c(ct, list(.default = readr::col_guess())))
      suppressWarnings(readr::read_csv(fname, show_col_types = FALSE,
                                       col_types = col_spec,
                                       locale = readr::locale(encoding = "UTF-8")))
    }, error = function(e) NULL)
    if (is.null(d) || nrow(d) == 0) return(NULL)
    coerce_dssat_csv(d)
  }
  
  clean_prior_outputs <- function() {
    for (f in c("summary.csv", "soilorg.csv", "soilni.csv", "soilwat.csv", "plantgro.csv")) {
      if (file.exists(f) && !file.remove(f)) stop("Could not remove stale output: ", f)
    }
  }

  build_run_results <- function(summary_df, fallback_trt = NULL) {
    if (is.null(summary_df) || nrow(summary_df) == 0) return(NULL)
    master_runs <- dplyr::tibble(RUNNO = summary_df$RUNNO)

    soil_org <- read_supp_file('soilorg.csv')
    if (!is.null(soil_org) && all(c("RUN", "SOMCT") %in% names(soil_org))) {
      soil_org_sum <- soil_org %>%
        dplyr::group_by(RUN) %>%
        dplyr::summarise(SOMCT_start = head(SOMCT, 1), SOMCT_end = tail(SOMCT, 1)) %>%
        dplyr::rename(RUNNO = RUN)
      soil_organic_summarized <- dplyr::left_join(master_runs, soil_org_sum, by = "RUNNO")
    } else {
      soil_organic_summarized <- master_runs %>% dplyr::mutate(SOMCT_start = NA_real_, SOMCT_end = NA_real_)
    }

    soil_ni <- read_supp_file('soilni.csv')
    if (!is.null(soil_ni) && "RUN" %in% names(soil_ni)) {
      sn_group <- soil_ni %>% dplyr::group_by(RUN)
      has_napc <- "NAPC" %in% names(soil_ni)
      has_nlcc <- "NLCC" %in% names(soil_ni)
      has_nim  <- "NI#M" %in% names(soil_ni)
      soil_ni_sum <- sn_group %>% dplyr::summarise(
        NAPC = if (has_napc) tail(NAPC, 1) else NA_real_,
        NLCC = if (has_nlcc) tail(NLCC, 1) else NA_real_,
        `NI#M` = if (has_nim) tail(`NI#M`, 1) else NA_real_
      ) %>% dplyr::rename(RUNNO = RUN)
      soilnitrogen_summarized <- dplyr::left_join(master_runs, soil_ni_sum, by = "RUNNO")
    } else {
      soilnitrogen_summarized <- master_runs %>% dplyr::mutate(NAPC = NA_real_, NLCC = NA_real_, `NI#M` = NA_real_)
    }

    soil_wat <- read_supp_file('soilwat.csv')
    if (!is.null(soil_wat) && "RUN" %in% names(soil_wat)) {
      sw_group <- soil_wat %>% dplyr::group_by(RUN)
      has_irc  <- "IR#C" %in% names(soil_wat)
      has_irrc <- "IRRC" %in% names(soil_wat)
      soil_wat_sum <- sw_group %>% dplyr::summarise(
        `IR#C` = if (has_irc) tail(`IR#C`, 1) else NA_real_,
        IRRC   = if (has_irrc) tail(IRRC, 1) else NA_real_
      ) %>% dplyr::rename(RUNNO = RUN)
      irrigation_summarized <- dplyr::left_join(master_runs, soil_wat_sum, by = "RUNNO")
    } else {
      irrigation_summarized <- master_runs %>% dplyr::mutate(`IR#C` = NA_real_, IRRC = NA_real_)
    }

    trt_col <- if ("TRNO" %in% names(summary_df) && !all(is.na(summary_df$TRNO))) {
      summary_df$TRNO
    } else if (!is.null(fallback_trt)) {
      rep(fallback_trt, nrow(summary_df))
    } else {
      summary_df$RUNNO
    }

    get_sum_col <- function(col, default = NA) {
      if (col %in% names(summary_df)) summary_df[[col]] else rep(default, nrow(summary_df))
    }

    raw_co2em <- suppressWarnings(as.numeric(get_sum_col("CO2EM", NA_real_)))

    data.frame(
      point_id = ID,
      run_number = summary_df$RUNNO,
      treatment = trt_col,
      crop_code = get_sum_col("CR", NA_character_),
      latitude = get_sum_col("LAT", NA_real_),
      longitude = get_sum_col("LONG", NA_real_),
      weather_station_id = get_sum_col("WSTA", NA_character_),
      soil_profile_id = get_sum_col("SOIL_ID", NA_character_),
      dssat_file_id = get_sum_col("EXNAME", NA_character_),
      dssat_description = get_sum_col("TNAM", NA_character_),
      planting_date = get_sum_col("PDAT", NA_real_),
      emergence_date = get_sum_col("EDAT", NA_real_),
      anthesis_date = get_sum_col("ADAT", NA_real_),
      maturity_date = get_sum_col("MDAT", NA_real_),
      harvest_date = get_sum_col("HDAT", NA_real_),
      year_planting = as.integer(get_sum_col("PYEAR", NA_integer_)),
      year_harvest = get_sum_col("HYEAR", NA_real_),
      top_weight_kg_ha = get_sum_col("CWAM", NA_real_),
      final_grain_kg_ha = get_sum_col("HWAM", NA_real_),
      pod_weight_kg_ha = get_sum_col("PWAM", NA_real_),
      seed_weight_kg = get_sum_col("HWUM", NA_real_),
      harvest_index = get_sum_col("HIAM", NA_real_),
      maximum_lai = get_sum_col("LAIX", NA_real_),
      removed_residue_kg_ha = get_sum_col("BWAH", NA_real_),
      soil_organic_carbon_start_kg_C_ha = soil_organic_summarized$SOMCT_start,
      soil_organic_carbon_end_kg_C_ha = soil_organic_summarized$SOMCT_end,
      soil_organic_carbon_delta_kg_C_ha = soil_organic_summarized$SOMCT_end - soil_organic_summarized$SOMCT_start,
      final_irrigation_applications_count = irrigation_summarized$`IR#C`,
      final_irrigation_amount_mm = irrigation_summarized$IRRC,
      inorganic_n_applied_count = soilnitrogen_summarized$`NI#M`,
      inorganic_n_applied_kg_ha = soilnitrogen_summarized$NAPC,
      nitrate_leaching_kg_ha = soilnitrogen_summarized$NLCC,
      cumulative_net_co2_emissions_kg_CO2_ha = raw_co2em * (44 / 12),
      dssat_co2em_kg_C_ha = raw_co2em,
      output_metric_schema = rep(2L, nrow(summary_df)),
      flux_period_basis = rep("DSSAT_season_not_calendar_year", nrow(summary_df)),
      soc_delta_period_basis = rep("first_to_last_recorded_soilorg_row", nrow(summary_df)),
      cumulative_n2o_emissions_kg_N_ha = get_sum_col("N2OEM", NA_real_),
      stringsAsFactors = FALSE
    )
  }

  tryCatch({
    
    # MODE A: EXPERIMENT 
    if (run_mode == "experiment") {
      batch_file_path <- file.path(getwd(), 'DSSBatch.V48')
      write_dssbatch(experiment_file, trt_vec, batch_file_path, run_mode = "experiment")
      clean_prior_outputs()
      run_dssat(".", dssat_exe_path, "B", timeout = timeout, dssat_root = dssat_root)

      if (!file.exists('summary.csv')) {
        has_summary_out <- file.exists("Summary.OUT")
        stop("DSSAT completed but produced no 'summary.csv'. ",
             if (has_summary_out) "Summary.OUT exists, so the FileX may still be configured for ASCII output. " else "",
             "For CSV parsing, the experiment file's OUTPUTS line must end in FMOPT = 'C'. ",
             "Also check ERROR.OUT, WARNING.OUT, INFO.OUT, and dssat_B_stdout_stderr.log in this folder.",
             call. = FALSE)
      }
      summary <- read_supp_file('summary.csv')
      if (is.null(summary) || nrow(summary) == 0) {
        stop("DSSAT produced an empty summary.csv; no result rows can be inferred.", call. = FALSE)
      } else {
        summary$PYEAR <- substr(summary$PDAT, 1, 4)
      }
      
      run_results <- build_run_results(summary)
      if (!is.null(run_results)) results <- rbind(results, run_results)
      
      # MODE B: SEQUENCE 
    } else if (run_mode == "sequence") {
      for (trt in trt_vec) {
        batch_file_path <- file.path(getwd(), 'DSSBatch.V48')
        write_dssbatch_sequence(experiment_file, trt, sequence_start, sequence_end, batch_file_path)
        clean_prior_outputs()
        run_dssat(".", dssat_exe_path, "Q", timeout = timeout, dssat_root = dssat_root)
        if (!file.exists('summary.csv')) {
          stop(sprintf(paste("trt %d: DSSAT produced no summary.csv (FMOPT must be 'C'; see ERROR.OUT,",
                             "WARNING.OUT and dssat_Q_stdout_stderr.log)."), trt), call. = FALSE)
        }
        summary <- read_supp_file('summary.csv')
        if (!is.null(summary) && nrow(summary) > 0) {
          summary$PYEAR <- substr(summary$PDAT, 1, 4)
          seq_results <- build_run_results(summary, fallback_trt = trt)
          if (!is.null(seq_results)) results <- rbind(results, seq_results)
        }
      } 
    } else {
      stop("run_mode must be either 'experiment' or 'sequence'", call. = FALSE)
    }

    # Coordinate overwrite fallback
    if (!is.null(points_df) && nrow(results) > 0) {
      pt_row <- points_df[points_df[[POINT_ID_COLUMN]] == ID, ]
      if (nrow(pt_row) > 0) {
        results$latitude <- as.numeric(pt_row[[LAT_COLUMN]])
        results$longitude <- as.numeric(pt_row[[LONG_COLUMN]])
      }
    }
    
    if (nrow(results) > 0) {
      staged <- tempfile(pattern = ".results-", tmpdir = ".")
      on.exit(unlink(staged), add = TRUE)
      readr::write_csv(results, staged, na = "")
      if (!file.rename(staged, result_path)) stop("Could not publish result: ", result_path)
    }

    # NOTE: run-folder cleanup is intentionally NOT done here. The pipelines
    # build the combined summary CSV by re-reading each point's results_<ID>.csv
    # from disk AFTER all points finish, so deleting the folder now would race
    # the combine step and yield an empty summary. The `cleanup_run_folders`
    # argument is kept for backward compatibility but is a no-op; deletion is
    # handled by the calling pipeline once the combined CSV has been written
    # (see dssat_main_pipeline.R / .py). This also matches the Python engine,
    # whose per-point worker never deletes its own folder.

    return(results)
    
  }, error = function(e) {
    log_run_error(sprintf("FATAL: %s", conditionMessage(e)))
    stop(e)
  })
}
