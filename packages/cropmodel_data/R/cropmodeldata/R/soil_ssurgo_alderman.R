# ==============================================================================
#  SOIL HELPER: SSURGO (USDA WEB SERVICE) - DSSAT profile generation (Alderman method)
#  Filename: soil_ssurgo_alderman.R
# ==============================================================================

# ---- Retry wrappers ----------------------------------------------------------
# NOTE: these are deliberately suffixed "_alderman" and return the RAW SDA result
# (data.frame, or NULL on failure). They must NOT be named robust_SDA_query /
# robust_SDA_spatialQuery: soil_ssurgo.R defines those names with a DIFFERENT
# contract (a list(ok=, data=, error=)), and because the package has no Collate:
# field, R sources files alphabetically — so an identically named definition here
# would silently override soil_ssurgo.R's and break SSURGO/gNATSGO (which expect
# the list form). Keep these names unique.
robust_SDA_query_alderman <- function(query, max_retries = 3, retry_delay_seconds = 5) {
  for (attempt in seq_len(max_retries)) {
    result <- try(soilDB::SDA_query(query), silent = TRUE)
    if (!inherits(result, "try-error")) return(result)
    Sys.sleep(retry_delay_seconds)
  }
  stop("SDA query failed after bounded retries: ", as.character(result))
}

robust_SDA_spatialQuery_alderman <- function(point_sf, what, max_retries = 3, retry_delay_seconds = 5) {
  for (attempt in seq_len(max_retries)) {
    result <- try(soilDB::SDA_spatialQuery(point_sf, what = what), silent = TRUE)
    if (!inherits(result, "try-error")) return(result)
    Sys.sleep(retry_delay_seconds)
  }
  stop("SDA spatial query failed after bounded retries: ", as.character(result))
}

# ---- Utility helpers ---------------------------------------------------------
`%||%` <- function(x, y) if (is.null(x) || length(x) == 0 || all(is.na(x))) y else x

safe_first_non_na <- function(x, default = NA) {
  x <- x[!is.na(x)]
  if (length(x) == 0) default else x[1]
}

coalesce_num <- function(...) {
  vals <- list(...)
  out <- vals[[1]]
  if (length(vals) == 1) return(out)
  n <- length(out)
  for (i in 2:length(vals)) {
    v <- if (length(vals[[i]]) == 1L && n > 1L) rep(vals[[i]], n) else vals[[i]]
    replace_idx <- is.na(out)
    out[replace_idx] <- v[replace_idx]
  }
  out
}

clip01 <- function(x) pmin(pmax(x, 0.001), 0.95)

sanitize_char <- function(x, default = "-99") {
  x <- gsub("\\s+", "", as.character(x))
  x[is.na(x) | x == ""] <- default
  x
}

append_log_line <- function(log_file, level = "INFO", context = "SSURGO", msg = "", id = NULL,
                            lock_timeout_seconds = 30, lock_retry_seconds = 0.05) {
  if (is.null(log_file) || length(log_file) == 0 || is.na(log_file)[1] || !nzchar(as.character(log_file)[1])) {
    return(invisible(NULL))
  }

  log_file <- as.character(log_file)[1]
  dir.create(dirname(log_file), recursive = TRUE, showWarnings = FALSE)
  lock_dir <- paste0(log_file, ".lockdir")
  start_time <- Sys.time()
  lock_acquired <- FALSE

  while (!lock_acquired) {
    lock_acquired <- isTRUE(suppressWarnings(dir.create(lock_dir, showWarnings = FALSE, recursive = FALSE)))
    if (lock_acquired) break

    waited <- as.numeric(difftime(Sys.time(), start_time, units = "secs"))
    if (is.finite(waited) && waited >= lock_timeout_seconds) {
      stop(sprintf("Timed out waiting for log lock: %s", lock_dir))
    }
    Sys.sleep(lock_retry_seconds)
  }

  on.exit({
    if (dir.exists(lock_dir)) unlink(lock_dir, recursive = TRUE, force = TRUE)
  }, add = TRUE)

  clean_msg <- gsub("[\r\n\t]+", " ", paste(as.character(msg), collapse = " "))
  id_part <- if (!is.null(id) && length(id) > 0 && !is.na(id)[1] && nzchar(as.character(id)[1])) {
    sprintf(" [ID=%s]", as.character(id)[1])
  } else {
    ""
  }
  pid_part <- sprintf(" [PID=%s]", Sys.getpid())
  line <- sprintf("[%s] [%s] [%s]%s%s %s",
                  format(Sys.time(), "%Y-%m-%d %H:%M:%S %Z"),
                  level,
                  context,
                  id_part,
                  pid_part,
                  clean_msg)
  cat(line, "\n", file = log_file, append = TRUE)
  invisible(NULL)
}

soil_helper_log <- function(log_file = NULL, level = "INFO", context = "SSURGO", msg = "", point_id = NULL) {
  try(append_log_line(log_file, level, context, msg, id = point_id), silent = TRUE)
  invisible(NULL)
}

# ---- Pedotransfer functions (adapted from csmsoil repo) ----------------------
soil_ptf_saxton_slll <- function(silt, clay, soc, bulk_density, coarse_fraction) {
  mapply(function(si,cl,oc,cf) {
    if (any(!is.finite(c(si,cl,oc,cf)))) return(NA_real_)
    if (cf < 0 || cf >= 1) stop("Coarse-fragment volume fraction must be in [0,1)")
    soil_saxton_rawls(100-si-cl,cl,oc*1.72,policy="strict",coefficient="alderman_legacy")$SLLL * (1-cf)
  },silt,clay,soc,coarse_fraction)
}

soil_ptf_saxton_sdul <- function(silt, clay, soc, bulk_density, coarse_fraction) {
  mapply(function(si,cl,oc,bd,cf) {
    if (any(!is.finite(c(si,cl,oc,cf)))) return(NA_real_)
    if (cf < 0 || cf >= 1) stop("Coarse-fragment volume fraction must be in [0,1)")
    est <- soil_saxton_rawls(100-si-cl,cl,oc*1.72,policy="strict",coefficient="alderman_legacy")
    soil_density_limited(est,bd)$SDUL * (1-cf)
  },silt,clay,soc,bulk_density,coarse_fraction)
}

soil_ptf_saxton_ssat <- function(silt, clay, soc, bulk_density, coarse_fraction) {
  mapply(function(si,cl,oc,bd,cf) {
    if (any(!is.finite(c(si,cl,oc,cf)))) return(NA_real_)
    if (cf < 0 || cf >= 1) stop("Coarse-fragment volume fraction must be in [0,1)")
    est <- soil_saxton_rawls(100-si-cl,cl,oc*1.72,policy="strict",coefficient="alderman_legacy")
    soil_density_limited(est,bd)$SSAT * (1-cf)
  },silt,clay,soc,bulk_density,coarse_fraction)
}

soil_ptf_saxton_ssks <- function(theta_s, theta_33, theta_1500, coarse_fraction, bulk_density) {
  # bulk_density retained for API compatibility; fragments are by volume.
  soil_saxton_conductivity(theta_s, theta_33, theta_1500, coarse_fraction)
}

soil_ptf_slu1 <- function(sat, pwp, depth) {
  if (any(depth > 15)) {
    lyr_gt15 <- which(depth > 15)[1]
    sat <- sat[1:lyr_gt15]
    pwp <- pwp[1:lyr_gt15]
    depth <- depth[1:lyr_gt15]
    depth[lyr_gt15] <- 15
  }
  sum((sat - pwp) / 2 * diff(c(0, depth)) * 10, na.rm = TRUE)
}

soil_ptf_nrcs_hsg <- function(ksat, depth) {
  if (any(depth > 50)) {
    gt50 <- which(depth > 50)[1]
    ksat_50 <- min(ksat[1:gt50], na.rm = TRUE)
  } else {
    ksat_50 <- min(ksat, na.rm = TRUE)
  }
  if (any(depth > 100)) {
    gt100 <- which(depth > 100)[1]
    ksat_100 <- min(ksat[1:gt100], na.rm = TRUE)
  } else {
    ksat_100 <- min(ksat, na.rm = TRUE)
  }
  sl_depth <- max(depth, na.rm = TRUE)
  hsg <- NA_real_
  if (!is.finite(ksat_50) || !is.finite(ksat_100) || !is.finite(sl_depth)) return(hsg)
  if ((ksat_50 > 40 * 0.36 && sl_depth >= 50 && sl_depth <= 100) || (ksat_100 > 10 * 0.36 && sl_depth > 100)) hsg <- 1
  else if ((ksat_50 <= 40 * 0.36 && ksat_50 > 10 * 0.36 && sl_depth >= 50 && sl_depth <= 100) || (ksat_100 <= 10 * 0.36 && ksat_100 > 4 * 0.36 && sl_depth > 100)) hsg <- 2
  else if ((ksat_50 <= 10 * 0.36 && ksat_50 > 1 * 0.36 && sl_depth >= 50 && sl_depth <= 100) || (ksat_100 <= 4 * 0.36 && ksat_100 > 0.4 * 0.36 && sl_depth > 100)) hsg <- 3
  else if ((ksat_50 <= 1 * 0.36 && sl_depth >= 50 && sl_depth <= 100) || sl_depth < 50 || (ksat_100 <= 0.4 * 0.36 && sl_depth > 100)) hsg <- 4
  hsg
}

soil_ptf_curve_number <- function(slope, hsg, ksat = NULL, depth = NULL) {
  if (missing(hsg) || all(is.na(hsg))) {
    hsg <- soil_ptf_nrcs_hsg(ksat, depth)
  }
  curve_number <- hsg
  curve_number[slope >= 0 & slope <= 2 & hsg == 1] <- 61
  curve_number[slope > 2 & slope <= 5 & hsg == 1] <- 64
  curve_number[slope > 5 & slope <= 10 & hsg == 1] <- 68
  curve_number[slope > 10 & hsg == 1] <- 71
  curve_number[slope >= 0 & slope <= 2 & hsg == 2] <- 73
  curve_number[slope > 2 & slope <= 5 & hsg == 2] <- 76
  curve_number[slope > 5 & slope <= 10 & hsg == 2] <- 80
  curve_number[slope > 10 & hsg == 2] <- 83
  curve_number[slope >= 0 & slope <= 2 & hsg == 3] <- 81
  curve_number[slope > 2 & slope <= 5 & hsg == 3] <- 84
  curve_number[slope > 5 & slope <= 10 & hsg == 3] <- 88
  curve_number[slope > 10 & hsg == 3] <- 91
  curve_number[slope >= 0 & slope <= 2 & hsg == 4] <- 84
  curve_number[slope > 2 & slope <= 5 & hsg == 4] <- 87
  curve_number[slope > 5 & slope <= 10 & hsg == 4] <- 91
  curve_number[slope > 10 & hsg == 4] <- 94
  curve_number[is.na(curve_number) | !is.finite(curve_number)] <- 73
  curve_number
}

sldr_from_drainage <- function(drainage) {
  switch(as.character(drainage),
         "Excessively drained" = 0.85,
         "Somewhat excessively drained" = 0.75,
         "Well drained" = 0.60,
         "Moderately well drained" = 0.40,
         "Somewhat poorly drained" = 0.25,
         "Poorly drained" = 0.05,
         "Very poorly drained" = 0.01,
         0.60)
}

# ---- SSURGO query helpers ----------------------------------------------------
sql_in_from_values <- function(x) {
  vals <- unique(na.omit(as.character(x)))
  if (length(vals) == 0) return("('')")
  escaped <- gsub("'", "''", vals, fixed = TRUE)
  paste0("(", paste(sprintf("'%s'", escaped), collapse = ","), ")")
}

.alderman_component_sql <- paste0(
  "SELECT component.compname, component.cokey, component.mukey, COALESCE(component.comppct_r,'') AS comppct_r, ",
  "COALESCE(component.hydgrp,'') AS hydgrp, COALESCE(component.slope_r,'') AS slope_r, ",
  "COALESCE(component.drainagecl,'') AS drainage, COALESCE(component.albedodry_r,'') AS albedodry_r ",
  "FROM component ",
  "INNER JOIN mapunit ON component.mukey = mapunit.mukey ",
  "INNER JOIN legend ON mapunit.lkey = legend.lkey ",
  "WHERE component.mukey IN %s AND legend.areaname "
)
.alderman_horizon_sql <- paste0(
  "SELECT chorizon.hzdept_r, chorizon.hzdepb_r, chorizon.dbovendry_r, ",
  "chorizon.dbtenthbar_r, chorizon.dbthirdbar_r, chorizon.dbfifteenbar_r, ",
  "chorizon.wsatiated_r, chorizon.wtenthbar_r, chorizon.wthirdbar_r, ",
  "chorizon.partdensity, chorizon.ksat_r, chorizon.wfifteenbar_r, ",
  "chorizon.sandtotal_r, chorizon.claytotal_r, chorizon.silttotal_r, ",
  "chorizon.om_r, chorizon.hzname, chfrags.fragvol_r AS fragvol_r, ",
  "chorizon.cokey FROM chorizon LEFT JOIN chfrags ON chfrags.chkey = chorizon.chkey ",
  "WHERE chorizon.cokey IN %s ORDER BY chorizon.cokey, chorizon.hzdepb_r"
)

# robust_SDA_query_alderman in the list(ok, data, error) form of the batch helpers.
.alderman_batch_query <- function(sql) {
  tryCatch(list(ok = TRUE, data = robust_SDA_query_alderman(sql), error = NA_character_),
           error = function(e) list(ok = FALSE, data = NULL, error = conditionMessage(e)))
}

# Attach batched SDA answers to the one-row frames in `rows`. The caller leaves out
# name lookups and STATSGO runs; a single point keeps the plain per-point queries.
.alderman_prefetch <- function(rows, lat_col, long_col, cl = NULL) {
  if (length(rows) < 2L) return(rows)
  query <- .alderman_batch_query
  coordinate <- function(column) vapply(rows, function(row) as.numeric(row[[column]]), numeric(1))
  found <- .sda_point_mukeys(coordinate(lat_col), coordinate(long_col), query, cl)
  components <- .sda_rows_by_key(unlist(found), paste0(.alderman_component_sql, "!= 'United States'"), "mukey", query, cl)
  units <- unique(Filter(length, found))
  names(units) <- vapply(units, paste, character(1), collapse = ";")
  dominant <- lapply(units, function(mukeys) {
    comp_tbl <- .sda_rows_for(components, mukeys)
    if (!is.null(comp_tbl) && nrow(comp_tbl) > 0) as.character(choose_dominant_component(comp_tbl)$cokey[1])
  })
  horizons <- .sda_rows_by_key(unlist(dominant), .alderman_horizon_sql, "cokey", query, cl)
  # Map units without a dominant component that has horizons use the weighted-layer fallback.
  no_horizons <- vapply(dominant, function(cokey) {
    hz <- .sda_rows_for(horizons, cokey)
    is.null(cokey) || (!is.null(hz) && nrow(hz) == 0)
  }, logical(1))
  bare <- unlist(units[no_horizons])
  tables <- list(
    components = components,
    bedrock = .sda_rows_by_key(bare, .sda_bedrock_sql, "mukey", query, cl),
    horizons = .sda_rows_by_key(bare, .sda_horizon_sql, "mukey", query, cl)
  )
  Map(function(row, mukeys) {
    answers <- .sda_point_answers(mukeys, tables)
    if (length(mukeys)) answers$component_horizons <- .sda_rows_for(horizons, dominant[[paste(mukeys, collapse = ";")]])
    attr(row, "prefetched") <- answers
    row
  }, rows, found)
}

get_point_component_table <- function(point_sf, point_id = NULL, log_file = NULL, STATSGO = FALSE, prefetched = NULL) {
  mukeys <- prefetched$mukeys
  batched <- !is.null(mukeys)
  if (!batched) {
    # soilDB's spatial query knows the SSURGO map only.
    spatial_hit <- if (STATSGO) NULL else robust_SDA_spatialQuery_alderman(point_sf, what = 'mukey')
    mukeys <- character(0)
    if (!is.null(spatial_hit) && 'mukey' %in% names(spatial_hit)) {
      mukeys <- unique(na.omit(as.character(spatial_hit$mukey)))
    }
  }

  if (length(mukeys) > 0) {
    soil_helper_log(log_file, "INFO", "SSURGO_COMPONENTS",
                    sprintf("Spatial query returned %d mukey(s): %s",
                            length(mukeys), paste(head(mukeys, 5), collapse = ", ")),
                    point_id = point_id)
  }

  if (length(mukeys) == 0 && !batched) {
    if (!STATSGO) soil_helper_log(log_file, "WARN", "SSURGO_COMPONENTS",
                    "Spatial query returned no mukey; trying WKT intersection fallback",
                    point_id = point_id)
    wkt <- sf::st_as_text(sf::st_geometry(point_sf))
    mukey_query <- paste0(
      "SELECT DISTINCT mu.mukey AS mukey ",
      "FROM mapunit mu ",
      "INNER JOIN legend lgd ON mu.lkey = lgd.lkey ",
      "WHERE mu.mukey IN (", .sda_point_mukey_sql(wkt, ssurgo = !STATSGO, statsgo = STATSGO), ") ",
      "AND ", if (STATSGO) "lgd.areaname = 'United States'" else "lgd.areaname != 'United States'"
    )
    mukey_out <- robust_SDA_query_alderman(mukey_query)
    if (!is.null(mukey_out) && nrow(mukey_out) > 0 && 'mukey' %in% names(mukey_out)) {
      mukeys <- unique(na.omit(as.character(mukey_out$mukey)))
      soil_helper_log(log_file, "INFO", "SSURGO_COMPONENTS",
                      sprintf("WKT intersection returned %d mukey(s): %s",
                              length(mukeys), paste(head(mukeys, 5), collapse = ", ")),
                      point_id = point_id)
    }
  }

  if (length(mukeys) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_COMPONENTS",
                    "No mukey could be resolved for this point",
                    point_id = point_id)
    return(NULL)
  }

  comp_tbl <- prefetched$components
  if (is.null(comp_tbl)) {
    comp_query <- paste0(.alderman_component_sql, if (STATSGO) "= 'United States'" else "!= 'United States'")
    comp_tbl <- robust_SDA_query_alderman(sprintf(comp_query, sql_in_from_values(mukeys)))
  }
  if (is.null(comp_tbl)) {
    soil_helper_log(log_file, "ERROR", "SSURGO_COMPONENTS",
                    "Component query returned NULL",
                    point_id = point_id)
    return(NULL)
  }
  if (nrow(comp_tbl) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_COMPONENTS",
                    sprintf("Component query returned 0 rows for mukey(s): %s", paste(mukeys, collapse = ";")),
                    point_id = point_id)
    return(NULL)
  }
  comp_tbl <- as.data.frame(comp_tbl)
  soil_helper_log(log_file, "INFO", "SSURGO_COMPONENTS",
                  sprintf("Component query returned %d row(s)", nrow(comp_tbl)),
                  point_id = point_id)
  comp_tbl
}

get_component_horizons <- function(cokey, point_id = NULL, log_file = NULL, prefetched = NULL) {
  hz <- prefetched$component_horizons
  if (is.null(hz)) hz <- robust_SDA_query_alderman(sprintf(.alderman_horizon_sql, sql_in_from_values(cokey)))
  if (is.null(hz)) {
    soil_helper_log(log_file, "ERROR", "SSURGO_HORIZONS",
                    sprintf("Horizon query returned NULL for cokey=%s", as.character(cokey)[1]),
                    point_id = point_id)
    return(NULL)
  }
  if (nrow(hz) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_HORIZONS",
                    sprintf("No horizons returned for cokey=%s", as.character(cokey)[1]),
                    point_id = point_id)
    return(NULL)
  }
  hz <- as.data.frame(hz)
  soil_helper_log(log_file, "INFO", "SSURGO_HORIZONS",
                  sprintf("Horizon query returned %d row(s) for cokey=%s", nrow(hz), as.character(cokey)[1]),
                  point_id = point_id)
  hz
}

choose_dominant_component <- function(comp_tbl) {
  comp_tbl <- comp_tbl %>%
    dplyr::mutate(comppct_r = suppressWarnings(as.numeric(comppct_r)),
                  slope_r = suppressWarnings(as.numeric(slope_r)),
                  albedodry_r = suppressWarnings(as.numeric(albedodry_r))) %>%
    dplyr::arrange(dplyr::desc(comppct_r), cokey)
  comp_tbl[1, , drop = FALSE]
}

# ---- Horizon-to-DSSAT conversion ---------------------------------------------
calc_sbdm <- function(h_tbl) {
  sbdm <- coalesce_num(h_tbl$dbtenthbar_r, h_tbl$dbthirdbar_r, h_tbl$dbovendry_r)
  as.numeric(sbdm)
}

is_coarse_texture <- function(sand, silt, clay) {
  (sand >= 85 & (silt + 1.5 * clay) <= 15) |
    ((sand >= 85 & sand < 90 & (silt + 1.5 * clay) >= 15) |
       (sand >= 70 & sand < 85 & (silt + 2 * clay) <= 30)) |
    ((clay <= 20 & sand >= 52 & (silt + 2 * clay) > 30) |
       (clay < 7 & silt < 50 & sand > 43 & sand < 52))
}

calc_sdul_measured <- function(h_tbl) {
  coarse <- is_coarse_texture(h_tbl$sandtotal_r, h_tbl$silttotal_r, h_tbl$claytotal_r)
  wthird <- h_tbl$wthirdbar_r / 100
  wtenth <- coalesce_num(h_tbl$wtenthbar_r / 100, wthird)
  ifelse(coarse, wtenth, wthird)
}

calc_ssat_measured <- function(h_tbl) {
  partdensity <- coalesce_num(h_tbl$partdensity, rep(2.65, nrow(h_tbl)))
  dbtenthbar_r <- ifelse(is.na(h_tbl$wtenthbar_r), NA, h_tbl$dbtenthbar_r)
  dbthirdbar_r <- ifelse(is.na(h_tbl$wthirdbar_r), NA, h_tbl$dbthirdbar_r)
  ssat_tenth <- 0.95 * (1 - dbtenthbar_r / partdensity)
  ssat_third <- 0.95 * (1 - dbthirdbar_r / partdensity)
  ssat_wsat <- h_tbl$wsatiated_r / 100
  coalesce_num(ssat_wsat, ssat_tenth, ssat_third, 0.95 * (1 - h_tbl$dbovendry_r / partdensity))
}

# ---- Spatial name queries coord filtering (adapted from csmsoil filter_mukey_by_coord) ----
filter_mukey_by_coord_alderman <- function(mukey_tbl, pt_geom, soil_name) {
  # Expanding search radii in meters (equivalent to 1km to 2000km)
  radii <- c(1e3, 1e4, 5e4, 1e5 * 1:10, 1e6 + 1e5 * 1:10)

  mukey_subset <- NULL
  for (radius in radii) {
    query_wkt <- pt_geom %>%
      sf::st_geometry() %>%
      sf::st_transform(crs = "+proj=aea +lat_1=29.5 +lat_2=45.5 +lat_0=23 +lon_0=-96 +x_0=0 +y_0=0 +ellps=GRS80 +datum=NAD83 +units=m +no_defs ") %>%
      sf::st_buffer(dist = radius) %>%
      sf::st_transform(crs = 4326) %>%
      sf::st_geometry() %>%
      sf::st_as_text()

    mukeys_in <- unique(na.omit(as.character(mukey_tbl$mukey)))
    q_wkt_mukey <- paste0(
      "SELECT mukey, muname FROM mapunit ",
      "WHERE mukey IN (SELECT * FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('", query_wkt, "')) ",
      "AND mukey IN ", sql_in_from_values(mukeys_in)
    )
    mukey_subset <- robust_SDA_query_alderman(q_wkt_mukey)
    if (!is.null(mukey_subset) && nrow(mukey_subset) > 0) break
  }

  if (is.null(mukey_subset) || nrow(mukey_subset) == 0) {
    return(mukey_tbl %>% dplyr::slice(1) %>% dplyr::pull(mukey))
  }

  if (nrow(mukey_subset) > 1) {
    mukeys_subset_in <- unique(na.omit(as.character(mukey_subset$mukey)))
    q_geom <- paste0(
      "SELECT G.MupolygonWktWgs84 AS geom, mapunit.mukey AS mukey ",
      "FROM mapunit CROSS APPLY SDA_Get_MupolygonWktWgs84_from_Mukey(mapunit.mukey) AS G ",
      "WHERE mukey IN ", sql_in_from_values(mukeys_subset_in)
    )
    mukey_geom <- robust_SDA_query_alderman(q_geom)
    if (!is.null(mukey_geom) && nrow(mukey_geom) > 0) {
      mukey_geom_sf <- sf::st_as_sf(as.data.frame(mukey_geom), wkt = "geom", crs = 4326) %>%
        sf::st_transform(crs = "+proj=aea +lat_1=29.5 +lat_2=45.5 +lat_0=23 +lon_0=-96 +x_0=0 +y_0=0 +ellps=GRS80 +datum=NAD83 +units=m +no_defs ")

      query_pt <- pt_geom %>%
        sf::st_as_sf() %>%
        sf::st_transform(crs = sf::st_crs(mukey_geom_sf))

      nearest_idx <- sf::st_nearest_feature(query_pt, mukey_geom_sf)
      nearest_mukey <- mukey_geom_sf$mukey[nearest_idx]
      return(nearest_mukey)
    }
  }

  mukey_subset$mukey[1]
}

# ---- Layer Discretization: Horizon-to-Standard-Layers aggregator ----
aggregate_horizons_to_standard_layers <- function(horizon_tbl, bedrock_depth) {
  all_layers <- list(
    "0-5cm" = c(0, 5), "5-20cm" = c(5, 20), "20-35cm" = c(20, 35),
    "35-50cm" = c(35, 50), "50-65cm" = c(50, 65), "65-80cm" = c(65, 80),
    "80-95cm" = c(80, 95), "95-110cm" = c(95, 110), "110-125cm" = c(110, 125),
    "125-140cm" = c(125, 140), "140-155cm" = c(140, 155), "155-170cm" = c(155, 170),
    "170-185cm" = c(170, 185), "185-200cm" = c(185, 200)
  )
  valid_layers <- all_layers[sapply(all_layers, function(x) x[1] < bedrock_depth)]
  if (length(valid_layers) > 0) {
    last <- length(valid_layers)
    if (valid_layers[[last]][2] > bedrock_depth) valid_layers[[last]][2] <- bedrock_depth
    names(valid_layers)[last] <- paste0(valid_layers[[last]][1], "-", valid_layers[[last]][2], "cm")
  } else {
    valid_layers <- list()
    valid_layers[[paste0("0-", bedrock_depth, "cm")]] <- c(0, bedrock_depth)
  }

  results_list <- lapply(names(valid_layers), function(layer_name) {
    d <- valid_layers[[layer_name]]
    top_d <- d[1]
    bot_d <- d[2]

    overlapping <- horizon_tbl %>%
      dplyr::mutate(
        adj_top = pmax(hzdept_r, top_d),
        adj_bottom = pmin(hzdepb_r, bot_d),
        thickness = adj_bottom - adj_top
      ) %>%
      dplyr::filter(thickness > 0)

    if (nrow(overlapping) == 0) return(NULL)

    total_thickness <- sum(overlapping$thickness, na.rm = TRUE)

    cols_to_avg <- c(
      "dbovendry_r", "dbtenthbar_r", "dbthirdbar_r", "dbfifteenbar_r",
      "wsatiated_r", "wtenthbar_r", "wthirdbar_r", "partdensity", "ksat_r",
      "wfifteenbar_r", "sandtotal_r", "claytotal_r", "silttotal_r", "om_r", "fragvol_r"
    )

    summarized <- list(
      hzdept_r = top_d,
      hzdepb_r = bot_d,
      cokey = overlapping$cokey[1],
      hzname = paste(unique(na.omit(overlapping$hzname)), collapse = "/")
    )

    for (col in cols_to_avg) {
      if (col %in% names(overlapping)) {
        val <- if (all(is.na(overlapping[[col]]))) {
          NA_real_
        } else {
          sum(overlapping[[col]] * overlapping$thickness, na.rm = TRUE) / total_thickness
        }
        summarized[[col]] <- val
      } else {
        summarized[[col]] <- NA_real_
      }
    }

    as.data.frame(summarized, stringsAsFactors = FALSE)
  })

  results_list <- results_list[!sapply(results_list, is.null)]
  if (length(results_list) == 0) return(NULL)
  dplyr::bind_rows(results_list)
}

build_dssat_profile_from_component <- function(component_row, horizon_tbl, point_id, lat, lon, log_file = NULL, standardize_layers = FALSE) {
  soil_helper_log(log_file, "INFO", "SSURGO_DOMINANT",
                  sprintf("Building dominant profile from cokey=%s with %d raw horizon row(s)",
                          as.character(component_row$cokey[1]), nrow(horizon_tbl)),
                  point_id = point_id)

  if (standardize_layers) {
    bedrock_depth <- max(suppressWarnings(as.numeric(horizon_tbl$hzdepb_r)), na.rm = TRUE)
    if (!is.finite(bedrock_depth) || is.na(bedrock_depth) || bedrock_depth <= 0) bedrock_depth <- 200

    horizon_tbl <- aggregate_horizons_to_standard_layers(horizon_tbl, bedrock_depth)
    if (is.null(horizon_tbl) || nrow(horizon_tbl) == 0) {
      soil_helper_log(log_file, "ERROR", "SSURGO_DOMINANT", "Layer standardization aggregated 0 layers", point_id = point_id)
      return(NULL)
    }
  }

  hz <- horizon_tbl %>%
    dplyr::mutate(dplyr::across(c(hzdept_r, hzdepb_r, dbovendry_r, dbtenthbar_r, dbthirdbar_r,
                    dbfifteenbar_r, wsatiated_r, wtenthbar_r, wthirdbar_r,
                    partdensity, ksat_r, wfifteenbar_r, sandtotal_r, claytotal_r,
                    silttotal_r, om_r, fragvol_r), ~ suppressWarnings(as.numeric(.)))) %>%
    dplyr::arrange(hzdepb_r) %>%
    dplyr::group_by(hzdepb_r, hzname, cokey) %>%
    dplyr::summarize(
      hzdept_r = suppressWarnings(min(hzdept_r, na.rm = TRUE)),
      dbovendry_r = mean(dbovendry_r, na.rm = TRUE),
      dbtenthbar_r = mean(dbtenthbar_r, na.rm = TRUE),
      dbthirdbar_r = mean(dbthirdbar_r, na.rm = TRUE),
      dbfifteenbar_r = mean(dbfifteenbar_r, na.rm = TRUE),
      wsatiated_r = mean(wsatiated_r, na.rm = TRUE),
      wtenthbar_r = mean(wtenthbar_r, na.rm = TRUE),
      wthirdbar_r = mean(wthirdbar_r, na.rm = TRUE),
      partdensity = mean(partdensity, na.rm = TRUE),
      ksat_r = mean(ksat_r, na.rm = TRUE),
      wfifteenbar_r = mean(wfifteenbar_r, na.rm = TRUE),
      sandtotal_r = mean(sandtotal_r, na.rm = TRUE),
      claytotal_r = mean(claytotal_r, na.rm = TRUE),
      silttotal_r = mean(silttotal_r, na.rm = TRUE),
      om_r = mean(om_r, na.rm = TRUE),
      fragvol_r = if (all(is.na(fragvol_r))) NA_real_ else sum(fragvol_r, na.rm = TRUE),
      .groups = "drop"
    )

  # replace non-finite summaries from all-NA groups
  for (nm in names(hz)) {
    if (is.numeric(hz[[nm]])) hz[[nm]][!is.finite(hz[[nm]])] <- NA_real_
  }

  if (any(is.finite(hz$fragvol_r) & (hz$fragvol_r < 0 | hz$fragvol_r >= 100)))
    stop("Coarse-fragment volume percent must be in [0,100)")
  hz$claytotal_r <- ifelse(
    is.na(hz$claytotal_r) & is.finite(hz$sandtotal_r) & is.finite(hz$silttotal_r),
    pmax(0, 100 - hz$sandtotal_r - hz$silttotal_r),
    hz$claytotal_r
  )
  hz$silttotal_r <- ifelse(
    is.na(hz$silttotal_r) & is.finite(hz$sandtotal_r) & is.finite(hz$claytotal_r),
    pmax(0, 100 - hz$sandtotal_r - hz$claytotal_r),
    hz$silttotal_r
  )
  for (field in c("claytotal_r","silttotal_r","om_r"))
    hz[[field]] <- vapply(hz[[field]],function(v) soil_predictor(v,0,field),numeric(1))
  hz$claytotal_r <- pmin(pmax(hz$claytotal_r, 0), 100)
  hz$silttotal_r <- pmin(pmax(hz$silttotal_r, 0), 100 - hz$claytotal_r)
  hz$hydraulic_bulk_density <- vapply(calc_sbdm(hz),function(v) soil_predictor(v,1.4,"bulk_density"),numeric(1))
  hz <- hz %>%
    dplyr::mutate(
      bedrock = grepl("(?:^|/|2|3)(?:R|Cr|B[a-z]*r)", dplyr::coalesce(hzname, ""), perl = TRUE),
      fragvol_raw = fragvol_r,
      fragvol_r = coalesce_num(fragvol_raw, 0),
      coarse_fraction = fragvol_r / 100,
      partdensity = coalesce_num(partdensity, 2.65),
      SBDM = hydraulic_bulk_density,
      SSAT_raw = calc_ssat_measured(.),
      SDUL_raw = calc_sdul_measured(.),
      SLLL_raw = wfifteenbar_r / 100,
      soc = om_r / 1.724,
      SLLL_ptf = soil_ptf_saxton_slll(
        silttotal_r, claytotal_r, soc,
        coalesce_num(SBDM, dbthirdbar_r, dbovendry_r, 1.4),
        coarse_fraction
      ),
      SDUL_ptf = soil_ptf_saxton_sdul(
        silttotal_r, claytotal_r, soc,
        coalesce_num(SBDM, dbthirdbar_r, dbovendry_r, 1.4),
        coarse_fraction
      ),
      SSAT_ptf = soil_ptf_saxton_ssat(
        silttotal_r, claytotal_r, soc,
        coalesce_num(SBDM, dbthirdbar_r, dbovendry_r, 1.4),
        coarse_fraction
      )
    ) %>%
    soil_alderman_frame() %>%
    dplyr::mutate(
      SLCF = ifelse(bedrock & is.na(fragvol_raw), 99, coalesce_num(fragvol_raw, 0)),
      SRGF = ifelse(bedrock, pmax(0.01, 1 - SLCF / 100), 1.0),
      SSKS = soil_alderman_conductivity(ksat_r, bedrock, SSAT, conductivity_theta33, SLLL, coarse_fraction),
      SLOC = coalesce_num(soc, 0),
      SLCL = claytotal_r,
      SLSI = silttotal_r,
      SLMH = sanitize_char(hzname, "-99"),
      SLNI = NA_real_,
      SLHW = NA_real_,
      SLHB = NA_real_,
      SCEC = NA_real_,
      SADC = NA_real_
    ) %>%
    dplyr::mutate(
      SLB = as.integer(round(hzdepb_r)),
      SBDM = coalesce_num(SBDM, dbthirdbar_r, dbovendry_r, 1.4),
      SALB = coalesce_num(as.numeric(component_row$albedodry_r), 0.13),
      SLDR = sldr_from_drainage(component_row$drainage),
      slope_r = suppressWarnings(as.numeric(component_row$slope_r)),
      hydgrp = as.character(component_row$hydgrp),
      SLRO = soil_ptf_curve_number(safe_first_non_na(slope_r, 0), ifelse(substr(hydgrp, 1, 1) %in% c("A","B","C","D"), match(substr(hydgrp, 1, 1), c("A","B","C","D")), NA_real_), SSKS, SLB)
    ) %>%
    dplyr::select(SLB, SLMH, SLLL, SDUL, SSAT, hydraulic_provenance, SRGF, SSKS, SBDM, SLOC,
           SLCL, SLSI, SLCF, SLNI, SLHW, SLHB, SCEC, SADC) %>%
    dplyr::filter(!is.na(SLB), SLB > 0) %>%
    dplyr::distinct(SLB, .keep_all = TRUE) %>%
    dplyr::arrange(SLB)

  if (nrow(hz) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_DOMINANT",
                    "Dominant component profile had 0 valid DSSAT layers after filtering",
                    point_id = point_id)
    return(NULL)
  }

  if (all(is.na(hz$SLLL)) || all(is.na(hz$SDUL)) || all(is.na(hz$SSAT))) {
    soil_helper_log(log_file, "ERROR", "SSURGO_DOMINANT",
                    "Dominant component profile has all NA for hydraulic properties",
                    point_id = point_id)
    return(NULL)
  }

  soil_helper_log(log_file, "INFO", "SSURGO_DOMINANT",
                  sprintf("Dominant profile retained %d DSSAT layer(s): %s",
                          nrow(hz), paste(hz$SLB, collapse = ",")),
                  point_id = point_id)

  slu1 <- soil_ptf_slu1(hz$SSAT, hz$SLLL, hz$SLB)
  if (!is.finite(slu1) || is.na(slu1)) slu1 <- 6

  list(
    profile_id = as.character(point_id),
    latitude = as.numeric(lat),
    longitude = as.numeric(lon),
    site = as.character(point_id),
    country = "USA",
    scs_family = "",
    scom = "SC",
    salb = {
      val <- suppressWarnings(as.numeric(component_row$albedodry_r[1]))
      if (is.null(val) || is.na(val) || val <= 0) 0.13 else val
    },
    slu1 = round(slu1, 1),
    sldr = sldr_from_drainage(component_row$drainage),
    slro = soil_ptf_curve_number(safe_first_non_na(suppressWarnings(as.numeric(component_row$slope_r)), 0),
                                 ifelse(substr(as.character(component_row$hydgrp), 1, 1) %in% c("A","B","C","D"),
                                        match(substr(as.character(component_row$hydgrp), 1, 1), c("A","B","C","D")),
                                        soil_ptf_nrcs_hsg(hz$SSKS, hz$SLB)),
                                 hz$SSKS, hz$SLB),
    slnf = 1,
    slpf = 1,
    smhb = "IB001",
    smpx = "IB001",
    smke = "IB001",
    layers = hz,
    metadata = data.frame(
      ID = as.character(point_id),
      SOIL_ID = as.character(point_id),
      mukey = as.character(component_row$mukey),
      cokey = as.character(component_row$cokey),
      compname = as.character(component_row$compname),
      comppct_r = suppressWarnings(as.numeric(component_row$comppct_r)),
      latitude = as.numeric(lat),
      longitude = as.numeric(lon),
      stringsAsFactors = FALSE
    )
  )
}

# ---- DSSAT writing -----------------------------------------------------------
format_dssat_decimal <- function(x, digits = 3, width = 5) {
  if (is.na(x) || x == -99) return(sprintf(paste0("%", width, "s"), "-99"))
  out <- sprintf(paste0("%", width, ".", digits, "f"), x)
  sub("^0", " ", out)
}

format_dssat_numeric <- function(x, width = 5, digits = 1) {
  if (is.na(x) || x == -99) return(sprintf(paste0("%", width, "s"), "-99"))
  sprintf(paste0("%", width, ".", digits, "f"), x)
}

write_dssat_soil_file <- function(profile, output_dir) {
  hydraulic <- as.matrix(profile$layers[, c("SLLL", "SDUL", "SSAT"), drop = FALSE])
  if (!nrow(hydraulic) || any(!is.finite(hydraulic)) ||
      any(hydraulic[, 1] < 0 | hydraulic[, 1] >= hydraulic[, 2] |
          hydraulic[, 2] >= hydraulic[, 3] | hydraulic[, 3] > 1))
    stop("Invalid or missing soil hydraulic limits; profile must be regenerated from usable source data")

  filename <- file.path(output_dir, paste0(profile$profile_id, ".SOL"))
  destination <- filename
  filename <- tempfile(".soil-",tmpdir=output_dir)
  con <- file(filename, open = "wt")
  on.exit({try(close(con),silent=TRUE); if (file.exists(filename)) unlink(filename)}, add = TRUE)

  writeLines("*SOILS: USA SSURGO Soil Profiles", con)
  writeLines("! Generated from SSURGO database using full-profile logic", con)
  writeLines("", con)
  writeLines(sprintf("*%-10s  %-11s %-5s %5.0f %s",
                     substr(profile$profile_id, 1, 10), "SSURGO", "-99",
                     max(profile$layers$SLB), "SSURGO Alderman profile"), con)
  writeLines("@SITE        COUNTRY          LAT     LONG SCS FAMILY", con)
  writeLines(sprintf(" %-11s %-11s %8.3f %8.3f %s",
                     substr(profile$site, 1, 11), profile$country,
                     profile$latitude, profile$longitude,
                     substr(profile$scs_family, 1, 20)), con)
  writeLines("@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE", con)
  writeLines(sprintf(" %5s %5.2f %5.1f %5.2f %5.0f %5.0f %5.0f %5s %5s %5s",
                     substr(profile$scom, 1, 5), profile$salb, profile$slu1,
                     profile$sldr, profile$slro, profile$slnf, profile$slpf,
                     profile$smhb, profile$smpx, profile$smke), con)
  writeLines("@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC", con)

  for (i in seq_len(nrow(profile$layers))) {
    lyr <- profile$layers[i, ]
    line <- sprintf(
      "%6d %5s %5s %5s %5s %5.2f %5s %5s %5s %5.1f %5.1f %5.0f %5s %5s %5s %5s %5s",
      as.integer(lyr$SLB),
      substr(sanitize_char(lyr$SLMH, "-99"), 1, 5),
      format_dssat_decimal(lyr$SLLL, 3, 5),
      format_dssat_decimal(lyr$SDUL, 3, 5),
      format_dssat_decimal(lyr$SSAT, 3, 5),
      coalesce_num(lyr$SRGF, 1),
      substring(.format_wth_value(lyr$SSKS, 2L), 2L),
      format_dssat_numeric(lyr$SBDM, 5, 2),
      format_dssat_numeric(lyr$SLOC, 5, 2),
      coalesce_num(lyr$SLCL, -99),
      coalesce_num(lyr$SLSI, -99),
      coalesce_num(lyr$SLCF, -99),
      ifelse(is.na(lyr$SLNI), "  -99", format_dssat_decimal(lyr$SLNI, 3, 5)),
      ifelse(is.na(lyr$SLHW), "  -99", format_dssat_decimal(lyr$SLHW, 3, 5)),
      ifelse(is.na(lyr$SLHB), "  -99", format_dssat_decimal(lyr$SLHB, 3, 5)),
      ifelse(is.na(lyr$SCEC), "  -99", format_dssat_decimal(lyr$SCEC, 3, 5)),
      ifelse(is.na(lyr$SADC), "  -99", format_dssat_decimal(lyr$SADC, 3, 5))
    )
    writeLines(line, con)
  }
  writeLines("", con)
  close(con)
  issue <- soil_file_issue(filename)
  if (!is.null(issue)) stop(issue)
  if (!file.rename(filename,destination)) stop("Cannot publish Alderman soil file")
  soil_write_hydraulic_provenance(profile$layers,destination,"SSURGO Alderman")
}

calculate_soil_properties_fallback <- function(soil_properties, top_depth, bottom_depth) {
  soil_properties$mukey <- "aggregate"
  result <- calculate_soil_properties(soil_properties, top_depth, bottom_depth)
  if (!nrow(result)) return(NULL)
  ok <- is.finite(result$clay_pct) & is.finite(result$sand_pct) & is.finite(result$silt_pct)
  if (any(ok)) {
    result$clay_pct[ok] <- pmin(pmax(result$clay_pct[ok], 0), 100)
    result$silt_pct[ok] <- pmin(pmax(result$silt_pct[ok], 0), 100 - result$clay_pct[ok])
  }
  result
}

build_simple_fallback_profile <- function(point_sf, point_id, lat, lon, comp_tbl = NULL, log_file = NULL, STATSGO = FALSE, prefetched = NULL) {
  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK", "Starting weighted-layer fallback profile build", point_id = point_id)
  mukeys <- prefetched$mukeys
  batched <- !is.null(mukeys)  # the batched point lookup returns SSURGO units only
  if (!batched) {
    spatial_hit <- if (STATSGO) {
      robust_SDA_query_alderman(.sda_point_mukey_sql(sf::st_as_text(sf::st_geometry(point_sf)), ssurgo = FALSE, statsgo = TRUE))
    } else robust_SDA_spatialQuery_alderman(point_sf, what = 'mukey')
    mukeys <- if (!is.null(spatial_hit) && 'mukey' %in% names(spatial_hit)) unique(na.omit(as.character(spatial_hit$mukey))) else character(0)
  }
  if (length(mukeys) > 0 && !batched) {
    source_condition <- if (STATSGO) "lgd.areaname = 'United States'" else "lgd.areaname != 'United States'"
    q_filter <- paste0(
      "SELECT mu.mukey FROM mapunit mu ",
      "INNER JOIN legend lgd ON mu.lkey = lgd.lkey ",
      "WHERE mu.mukey IN ", sql_in_from_values(mukeys),
      " AND ", source_condition
    )
    res_filter <- robust_SDA_query_alderman(q_filter)
    if (!is.null(res_filter) && nrow(res_filter) > 0) {
      mukeys <- unique(na.omit(as.character(res_filter$mukey)))
    } else {
      mukeys <- character(0)
    }
  }
  if (length(mukeys) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK", "No mukey found from fallback spatial query matching source criteria", point_id = point_id)
    return(NULL)
  }
  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK",
                  sprintf("Fallback spatial query returned %d mukey(s): %s", length(mukeys), paste(head(mukeys, 5), collapse = ", ")),
                  point_id = point_id)

  bedrock_data <- prefetched$bedrock
  if (is.null(bedrock_data)) bedrock_data <- robust_SDA_query_alderman(sprintf(.sda_bedrock_sql, sql_in_from_values(mukeys)))
  bedrock_depth <- 200
  if (!is.null(bedrock_data) && nrow(bedrock_data) > 0 && 'brockdepmin' %in% names(bedrock_data)) {
    bd_vals <- suppressWarnings(as.numeric(bedrock_data$brockdepmin))
    bd_vals <- bd_vals[is.finite(bd_vals)]
    if (length(bd_vals) > 0) bedrock_depth <- min(bd_vals)
  } else {
    soil_helper_log(log_file, "WARN", "SSURGO_FALLBACK",
                    "Bedrock query returned no usable rows; defaulting bedrock depth to 200 cm",
                    point_id = point_id)
  }
  if (!is.finite(bedrock_depth) || is.na(bedrock_depth) || bedrock_depth <= 0) bedrock_depth <- 200

  all_layers <- list(
    '0-5cm' = c(0, 5), '5-20cm' = c(5, 20), '20-35cm' = c(20, 35),
    '35-50cm' = c(35, 50), '50-65cm' = c(50, 65), '65-80cm' = c(65, 80),
    '80-95cm' = c(80, 95), '95-110cm' = c(95, 110), '110-125cm' = c(110, 125),
    '125-140cm' = c(125, 140), '140-155cm' = c(140, 155), '155-170cm' = c(155, 170),
    '170-185cm' = c(170, 185), '185-200cm' = c(185, 200)
  )
  valid_layers <- all_layers[sapply(all_layers, function(x) x[1] < bedrock_depth)]
  if (length(valid_layers) > 0) {
    last <- length(valid_layers)
    if (valid_layers[[last]][2] > bedrock_depth) valid_layers[[last]][2] <- bedrock_depth
    names(valid_layers)[last] <- paste0(valid_layers[[last]][1], '-', valid_layers[[last]][2], 'cm')
  } else {
    valid_layers <- list(c(0, bedrock_depth))
    names(valid_layers) <- paste0('0-', bedrock_depth, 'cm')
  }
  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK",
                  sprintf("Fallback using bedrock depth %.1f cm and %d target layer(s)", bedrock_depth, length(valid_layers)),
                  point_id = point_id)

  q_soil <- paste0(
    "SELECT component.mukey, component.cokey, component.comppct_r, ",
    "chorizon.hzdept_r, chorizon.hzdepb_r, chorizon.claytotal_r, ",
    "chorizon.sandtotal_r, chorizon.om_r, chorizon.dbthirdbar_r ",
    "FROM component INNER JOIN chorizon ON component.cokey = chorizon.cokey ",
    "WHERE component.mukey IN ", sql_in_from_values(mukeys)
  )
  props <- prefetched$horizons
  if (is.null(props)) props <- robust_SDA_query_alderman(q_soil)
  if (is.null(props)) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK", "Fallback property query returned NULL", point_id = point_id)
    return(NULL)
  }
  if (nrow(props) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK", "Fallback property query returned 0 rows", point_id = point_id)
    return(NULL)
  }
  props <- as.data.frame(props)
  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK",
                  sprintf("Fallback property query returned %d horizon row(s)", nrow(props)),
                  point_id = point_id)

  results_list <- lapply(names(valid_layers), function(layer_name) {
    d <- valid_layers[[layer_name]]
    cp <- calculate_soil_properties_fallback(props, d[1], d[2])
    if (!is.null(cp) && nrow(cp) > 0) cp$depth_range <- layer_name
    cp
  })
  layer_ok <- vapply(results_list, function(x) !is.null(x) && nrow(x) > 0, logical(1))
  results_list <- results_list[layer_ok]
  if (length(results_list) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK",
                    sprintf("Fallback produced 0 valid aggregated layers out of %d target layer(s)", length(valid_layers)),
                    point_id = point_id)
    return(NULL)
  }

  results_df <- dplyr::bind_rows(results_list)
  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK",
                  sprintf("Fallback aggregated %d valid layer row(s)", nrow(results_df)),
                  point_id = point_id)
  dom_comp <- if (!is.null(comp_tbl) && nrow(comp_tbl) > 0) choose_dominant_component(comp_tbl) else data.frame(cokey = NA_character_, mukey = mukeys[1], compname = 'SSURGO', comppct_r = NA_real_, hydgrp = NA_character_, slope_r = NA_real_, drainage = NA_character_, albedodry_r = NA_real_, stringsAsFactors = FALSE)

  results_df <- soil_alderman_fallback_hydraulics(results_df)
  layers <- results_df %>%
    dplyr::mutate(
      depth_num = as.numeric(sub('.*-', '', sub('cm', '', depth_range))),
      soc = om_pct / 1.724,
      SLB = as.integer(round(depth_num)),
      SLMH = '-99',
      SRGF = 1.0,
      SSKS = soil_ptf_saxton_ssks(SSAT, SDUL, SLLL, 0, coalesce_num(bulk_density, 1.4)),
      SBDM = coalesce_num(bulk_density, 1.4),
      SLOC = coalesce_num(soc, 0),
      SLCL = coalesce_num(clay_pct, -99),
      SLSI = coalesce_num(silt_pct, -99),
      SLCF = 0,
      SLNI = NA_real_,
      SLHW = NA_real_,
      SLHB = NA_real_,
      SCEC = NA_real_,
      SADC = NA_real_
    ) %>%
    dplyr::select(SLB, SLMH, SLLL, SDUL, SSAT, hydraulic_provenance, SRGF, SSKS, SBDM, SLOC,
           SLCL, SLSI, SLCF, SLNI, SLHW, SLHB, SCEC, SADC) %>%
    dplyr::arrange(SLB)

  if (nrow(layers) == 0) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK", "Fallback layers table is empty after DSSAT formatting", point_id = point_id)
    return(NULL)
  }

  if (all(is.na(layers$SLLL)) || all(is.na(layers$SDUL)) || all(is.na(layers$SSAT))) {
    soil_helper_log(log_file, "ERROR", "SSURGO_FALLBACK", "Fallback profile has all NA for hydraulic properties", point_id = point_id)
    return(NULL)
  }

  soil_helper_log(log_file, "INFO", "SSURGO_FALLBACK",
                  sprintf("Fallback profile retained %d DSSAT layer(s): %s",
                          nrow(layers), paste(layers$SLB, collapse = ",")),
                  point_id = point_id)

  slu1 <- soil_ptf_slu1(layers$SSAT, layers$SLLL, layers$SLB)
  if (!is.finite(slu1) || is.na(slu1)) slu1 <- 6

  list(
    profile_id = as.character(point_id),
    latitude = as.numeric(lat),
    longitude = as.numeric(lon),
    site = as.character(point_id),
    country = 'USA',
    scs_family = '',
    scom = 'SC',
    salb = {
      val <- suppressWarnings(as.numeric(dom_comp$albedodry_r[1]))
      if (is.null(val) || is.na(val) || val <= 0) 0.13 else val
    },
    slu1 = round(slu1, 1),
    sldr = sldr_from_drainage(dom_comp$drainage %||% 'Well drained'),
    slro = soil_ptf_curve_number(
      safe_first_non_na(suppressWarnings(as.numeric(dom_comp$slope_r)), 0),
      ifelse(substr(as.character(dom_comp$hydgrp), 1, 1) %in% c('A', 'B', 'C', 'D'),
             match(substr(as.character(dom_comp$hydgrp), 1, 1), c('A', 'B', 'C', 'D')),
             2),
      layers$SSKS, layers$SLB
    ),
    slnf = 1,
    slpf = 1,
    smhb = 'IB001',
    smpx = 'IB001',
    smke = 'IB001',
    layers = layers,
    metadata = data.frame(
      ID = as.character(point_id),
      SOIL_ID = as.character(point_id),
      mukey = paste(mukeys, collapse = ';'),
      cokey = as.character(dom_comp$cokey[1] %||% NA_character_),
      compname = as.character(dom_comp$compname[1] %||% 'SSURGO'),
      comppct_r = suppressWarnings(as.numeric(dom_comp$comppct_r[1])),
      latitude = as.numeric(lat),
      longitude = as.numeric(lon),
      stringsAsFactors = FALSE
    )
  )
}

# ---- Point processor ---------------------------------------------------------
process_one_ssurgo_point <- function(point_data_row, id_col, lat_col, long_col, output_dir_individual, log_file = NULL,
                                     soil_name = NULL, STATSGO = FALSE, standardize_layers = FALSE) {
  point_id <- as.character(point_data_row[[id_col]])
  lat <- as.numeric(point_data_row[[lat_col]])
  lon <- as.numeric(point_data_row[[long_col]])
  point_sf <- sf::st_as_sf(point_data_row, coords = c(long_col, lat_col), crs = 4326)

  soil_helper_log(log_file, "INFO", "SSURGO_POINT", "Starting SSURGO point processing", point_id = point_id)
  profile <- NULL

  if (!is.null(soil_name) && !is.na(soil_name) && soil_name != "") {
    profile <- pull_profile_by_name_alderman(
      soil_name = soil_name,
      pt_geom = point_sf,
      lat = lat,
      long = lon,
      SSURGO = !STATSGO,
      STATSGO = STATSGO,
      standardize_layers = standardize_layers,
      log_file = log_file,
      profile_id = point_id
    )
  } else {
    prefetched <- attr(point_data_row, "prefetched")
    comp_tbl <- get_point_component_table(point_sf, point_id = point_id, log_file = log_file, STATSGO = STATSGO, prefetched = prefetched)
    if (!is.null(comp_tbl) && nrow(comp_tbl) > 0) {
      component_row <- choose_dominant_component(comp_tbl)
      soil_helper_log(log_file, "INFO", "SSURGO_POINT",
                      sprintf("Selected dominant component cokey=%s compname=%s comppct_r=%s",
                              as.character(component_row$cokey[1]),
                              as.character(component_row$compname[1]),
                              as.character(component_row$comppct_r[1])),
                      point_id = point_id)
      horizon_tbl <- get_component_horizons(component_row$cokey[1], point_id = point_id, log_file = log_file, prefetched = prefetched)
      if (!is.null(horizon_tbl) && nrow(horizon_tbl) > 0) {
        profile <- build_dssat_profile_from_component(
          component_row, horizon_tbl, point_id, lat, lon,
          log_file = log_file, standardize_layers = standardize_layers
        )
        if (!is.null(profile)) {
          soil_helper_log(log_file, "INFO", "SSURGO_POINT", "Built profile from dominant component/horizon data", point_id = point_id)
        } else {
          soil_helper_log(log_file, "WARN", "SSURGO_POINT", "Dominant component profile builder returned NULL", point_id = point_id)
        }
      } else {
        soil_helper_log(log_file, "WARN", "SSURGO_POINT", "No horizons available for dominant component; skipping to fallback", point_id = point_id)
      }
    } else {
      soil_helper_log(log_file, "WARN", "SSURGO_POINT", "No component table available; skipping to fallback", point_id = point_id)
    }

    if (is.null(profile)) {
      soil_helper_log(log_file, "WARN", "SSURGO_POINT", "Falling back to weighted-layer SSURGO profile logic", point_id = point_id)
      profile <- build_simple_fallback_profile(point_sf, point_id, lat, lon, comp_tbl, log_file = log_file, STATSGO = STATSGO, prefetched = prefetched)
    }
  }

  if (is.null(profile)) {
    soil_helper_log(log_file, "ERROR", "SSURGO_POINT", "No soil profile could be generated for this point", point_id = point_id)
    cropmodeldata::record_provider_outcome(output_dir_individual, point_id, "no_data", "No soil profile after successful SDA queries")
    return(NULL)
  }

  write_dssat_soil_file(profile, output_dir_individual)
  soil_helper_log(log_file, "INFO", "SSURGO_POINT", sprintf("Wrote soil profile to %s", file.path(output_dir_individual, paste0(point_id, ".SOL"))), point_id = point_id)
  profile$metadata
}

# Atomically publish one row per grid point (ID, SOIL_ID, component, coordinates).
# `metadata` holds this run's profiles. Component details of points `completed` in an
# earlier run come from the mapping that is being replaced.
.alderman_write_mapping <- function(path, points, metadata, completed, id_col) {
  details <- c("mukey", "cokey", "compname", "comppct_r")
  as_text <- function(frame, id) {
    frame <- as.data.frame(frame)[, c(id, details), drop = FALSE]
    names(frame)[1] <- "ID"
    frame[] <- lapply(frame, as.character)
    frame
  }
  known <- lapply(metadata, as_text, id = "ID")
  if (file.exists(path)) {
    old <- readr::read_csv(path, col_types = readr::cols(.default = readr::col_character()), show_col_types = FALSE)
    if (all(c(id_col, details) %in% names(old))) {
      old <- as_text(old, id_col)
      known <- c(list(old[!is.na(old$mukey) & old$ID %in% completed, , drop = FALSE]), known)
    }
  }
  known <- dplyr::bind_rows(known)
  mapping <- data.frame(ID = points$ID, SOIL_ID = points$ID)
  if (nrow(known) > 0) {
    known <- known[!duplicated(known$ID, fromLast = TRUE), , drop = FALSE]
    mapping <- cbind(mapping, known[match(mapping$ID, known$ID), details, drop = FALSE])
  }
  mapping <- cbind(mapping, points[, c("latitude", "longitude")])
  names(mapping)[1] <- id_col
  stage <- tempfile(".soil-map-", tmpdir = dirname(path))
  on.exit(unlink(stage), add = TRUE)
  readr::write_csv(mapping, stage)
  if (!file.rename(stage, path)) stop("Could not atomically publish soil mapping")
}

# ---- Main entry point expected by pipeline ----------------------------------
#' Process soils via SSURGO dominant-component/Saxton-Rawls PTF logic
#'
#' @export
process_soils_ssurgo_alderman <- function(grid_points, output_dir_csv, output_dir_individual, n_cores,
                                          id_col, lat_col, long_col, format_sql_func, log_file = NULL,
                                          soil_names = NULL, STATSGO = FALSE, standardize_layers = FALSE) {
  provider_prepare_output(output_dir_individual, "process_soils_ssurgo_alderman")
  message("Starting SSURGO Processing (dominant component/measured tension fallbacks)...")
  soil_helper_log(log_file, "INFO", "SSURGO_MAIN", "Starting SSURGO Processing (dominant component/measured tension fallbacks)")

  n_cores <- as.integer(n_cores)
  if (is.na(n_cores) || n_cores < 1) {
    stop("n_cores must be a positive integer.")
  }

  grid_df <- grid_points %>% sf::st_drop_geometry() %>% as.data.frame()
  if (!lat_col %in% names(grid_df)) grid_df[[lat_col]] <- sf::st_coordinates(grid_points)[, 2]
  if (!long_col %in% names(grid_df)) grid_df[[long_col]] <- sf::st_coordinates(grid_points)[, 1]
  grid_df[[id_col]] <- as.character(grid_df[[id_col]])
  grid_df$.row_idx <- seq_len(nrow(grid_df))

  if (is.null(soil_names)) {
    if ("soil_name" %in% names(grid_df)) {
      soil_names <- grid_df[["soil_name"]]
    } else if ("soil_names" %in% names(grid_df)) {
      soil_names <- grid_df[["soil_names"]]
    } else if ("compname" %in% names(grid_df)) {
      soil_names <- grid_df[["compname"]]
    }
  }

  dir.create(dirname(output_dir_csv), recursive = TRUE, showWarnings = FALSE)
  dir.create(output_dir_individual, recursive = TRUE, showWarnings = FALSE)

  existing_files <- if (dir.exists(output_dir_individual)) tools::file_path_sans_ext(list.files(output_dir_individual, pattern = "\\.SOL$")) else character(0)
  points <- data.frame(ID = grid_df[[id_col]], latitude = grid_df[[lat_col]], longitude = grid_df[[long_col]])
  missing_mask <- !(grid_df[[id_col]] %in% existing_files)
  points_to_process <- grid_df[missing_mask, , drop = FALSE]

  message(sprintf("Resume Check: Found %d existing profiles. Processing %d remaining points.",
                  nrow(grid_df) - nrow(points_to_process), nrow(points_to_process)))
  soil_helper_log(log_file, "INFO", "SSURGO_MAIN", sprintf("Resume check: %d existing profiles, %d remaining points.",
                  nrow(grid_df) - nrow(points_to_process), nrow(points_to_process)))

  if (nrow(points_to_process) == 0) {
    # ensure mapping CSV exists / is refreshed
    .alderman_write_mapping(output_dir_csv, points, list(), existing_files, id_col)
    message("All soil profiles already exist. SSURGO processing skipped.")
    soil_helper_log(log_file, "INFO", "SSURGO_MAIN", "All soil profiles already exist. SSURGO processing skipped.")
    return(TRUE)
  }

  point_failed <- function(row_df, error) {
    point_id <- as.character(row_df[[id_col]][1])
    cropmodeldata::record_provider_outcome(output_dir_individual, point_id, "retryable", conditionMessage(error))
    message(sprintf("SSURGO point %s failed: %s", point_id, conditionMessage(error)))
    soil_helper_log(log_file, "ERROR", "SSURGO_POINT", conditionMessage(error), point_id = point_id)
    NULL
  }
  process_point_wrapper <- function(row_df) {
    idx <- row_df$.row_idx[1]
    soil_name <- if (!is.null(soil_names)) soil_names[idx] else NULL
    tryCatch(
      process_one_ssurgo_point(
        row_df, id_col, lat_col, long_col, output_dir_individual,
        log_file = log_file, soil_name = soil_name, STATSGO = STATSGO,
        standardize_layers = standardize_layers
      ),
      error = function(e) point_failed(row_df, e)
    )
  }

  total_points <- nrow(points_to_process)
  chunk_size <- .sda_points_per_block
  num_chunks <- ceiling(total_points / chunk_size)
  message(sprintf("Processing %d points in %d chunks...", total_points, num_chunks))
  soil_helper_log(log_file, "INFO", "SSURGO_MAIN", sprintf("Processing %d points in %d chunks.", total_points, num_chunks))

  all_metadata <- list()
  if (.Platform$OS.type == "windows" && n_cores > 1) {
    cl <- parallel::makeCluster(n_cores)
    on.exit(parallel::stopCluster(cl), add = TRUE)
    parallel::clusterEvalQ(cl, suppressPackageStartupMessages({library(soilDB); library(sf); library(dplyr); library(tidyr); library(stringr); library(readr)}))
    helper_env <- parent.env(environment())
    if (!isNamespace(helper_env)) {
      helper_names <- ls(helper_env, all.names = TRUE)
      helper_names <- helper_names[vapply(helper_names, function(nm) is.function(get(nm, envir=helper_env)), logical(1))]
      parallel::clusterExport(cl, helper_names, envir=helper_env)
    }
    parallel::clusterExport(cl,
                  varlist = c(
                    "robust_SDA_query_alderman", "robust_SDA_spatialQuery_alderman", "%||%",
                    "safe_first_non_na", "coalesce_num", "clip01", "sanitize_char", "sql_in_from_values",
                    "soil_ptf_saxton_slll", "soil_ptf_saxton_sdul", "soil_ptf_saxton_ssat",
                    "soil_ptf_saxton_ssks", "soil_ptf_slu1", "soil_ptf_nrcs_hsg",
                    "soil_ptf_curve_number", "sldr_from_drainage",
                    "get_point_component_table", "get_component_horizons", "choose_dominant_component",
                    "calc_sbdm", "is_coarse_texture", "calc_sdul_measured", "calc_ssat_measured",
                    "calculate_soil_properties_fallback", "build_simple_fallback_profile",
                    "build_dssat_profile_from_component", "format_dssat_decimal", "format_dssat_numeric",
                    "write_dssat_soil_file", "append_log_line", "soil_helper_log", "process_one_ssurgo_point", "process_point_wrapper", "point_failed",
                    "id_col", "lat_col", "long_col", "output_dir_individual", "log_file",
                    "filter_mukey_by_coord_alderman", "aggregate_horizons_to_standard_layers",
                    "pull_profile_by_name_alderman", "pull_profile_by_coords_alderman",
                    "soil_names", "STATSGO", "standardize_layers"
                  ),
                  envir = environment())
  } else if (.soil_use_fork(n_cores)) {
    cl <- max(1, n_cores)
  } else {
    # macOS must avoid fork after native GIS/network libraries initialize.
    # Use in-process execution there rather than disabling Apple fork safety.
    # Keep single-core runs in-process so local mocks and lightweight tests do
    # not fall through to live SDA requests in a worker process.
    cl <- NULL
  }

  for (i in seq_len(num_chunks)) {
    start_idx <- (i - 1) * chunk_size + 1
    end_idx <- min(i * chunk_size, total_points)
    message(sprintf("  > Chunk %d/%d (Points %d-%d)", i, num_chunks, start_idx, end_idx))
    soil_helper_log(log_file, "INFO", "SSURGO_CHUNK", sprintf("Chunk %d/%d (Points %d-%d)", i, num_chunks, start_idx, end_idx))
    chunk_data <- points_to_process[start_idx:end_idx, , drop = FALSE]
    chunk_list <- split(chunk_data, seq_len(nrow(chunk_data)))
    # Name lookups and STATSGO runs keep their own queries.
    by_name <- if (is.null(soil_names)) rep(FALSE, nrow(chunk_data)) else
      !is.na(soil_names[chunk_data$.row_idx]) & soil_names[chunk_data$.row_idx] != ""
    if (!STATSGO) chunk_list[!by_name] <- .alderman_prefetch(chunk_list[!by_name], lat_col, long_col, cl)
    chunk_results <- .soil_each_point(chunk_list, process_point_wrapper, cl, function(row_df)
      point_failed(row_df, simpleError(.soil_worker_ended)))
    valid_results <- chunk_results[!vapply(chunk_results, is.null, logical(1))]
    if (length(valid_results) > 0) all_metadata[[length(all_metadata) + 1]] <- dplyr::bind_rows(valid_results)
    soil_helper_log(log_file, "INFO", "SSURGO_CHUNK", sprintf("Chunk %d produced %d valid profiles.", i, length(valid_results)))
    # An interrupted run keeps its component details. Every chunk up to 99,000 points;
    # the whole file is rewritten, so larger grids write it at most 100 times.
    if (i %% max(1, num_chunks %/% 50) == 0 && length(all_metadata) > 0)
      .alderman_write_mapping(output_dir_csv, points, all_metadata, existing_files, id_col)
    rm(chunk_data, chunk_list, chunk_results, valid_results)
    gc()
  }

  new_mapping <- if (length(all_metadata) > 0) dplyr::bind_rows(all_metadata) else data.frame()
  existing_files_after <- if (dir.exists(output_dir_individual)) tools::file_path_sans_ext(list.files(output_dir_individual, pattern = "\\.SOL$")) else character(0)
  if (nrow(new_mapping) == 0) {
    if (length(existing_files_after) > 0) {
      soil_helper_log(log_file, "WARN", "SSURGO_MAIN",
                      sprintf("No new soil profiles were created in this run, but %d existing individual .SOL files are already present. Continuing without abort.",
                              length(existing_files_after)))
      if (!file.exists(output_dir_csv)) {
        base_mapping_fallback <- grid_df %>%
          dplyr::transmute(
            !!id_col := .data[[id_col]],
            SOIL_ID = .data[[id_col]],
            latitude = .data[[lat_col]],
            longitude = .data[[long_col]]
          )
        readr::write_csv(base_mapping_fallback, output_dir_csv)
        soil_helper_log(log_file, "WARN", "SSURGO_MAIN",
                        sprintf("No existing mapping CSV found. Wrote fallback mapping CSV without component metadata: %s", output_dir_csv))
      } else {
        soil_helper_log(log_file, "INFO", "SSURGO_MAIN",
                        sprintf("Keeping existing soil mapping CSV unchanged: %s", output_dir_csv))
      }
      message("No new soil profiles were created in this run, but existing .SOL files were found. Continuing without abort.")
      return(TRUE)
    }
    soil_helper_log(log_file, "ERROR", "SSURGO_MAIN", "SSURGO_Alderman did not generate any individual .SOL files. Check SDA access and per-point query logic.")
    stop("No soil profiles generated by SSURGO_Alderman; see per-point outcomes for missing data versus retryable errors.")
  }
  .alderman_write_mapping(output_dir_csv, points, all_metadata, existing_files, id_col)
  soil_helper_log(log_file, "INFO", "SSURGO_MAIN", sprintf("Wrote soil mapping CSV: %s", output_dir_csv))
  message("SSURGO Processing Complete.")
  soil_helper_log(log_file, "INFO", "SSURGO_MAIN", "SSURGO Processing Complete.")
  TRUE
}

# ---- Soil Pull by Name / Coordinates API -------------------------------------

.alderman_point_geometry <- function(pt_geom = NULL, lat = NULL, long = NULL, lon = NULL,
                                     required = FALSE) {
  if (!is.null(long) && !is.null(lon) &&
      !isTRUE(all.equal(as.numeric(long), as.numeric(lon)))) {
    stop("lon and long were both supplied with different values.", call. = FALSE)
  }
  if (is.null(long)) long <- lon
  if (is.null(pt_geom) && !is.null(lat) && !is.null(long)) {
    pt_geom <- sf::st_sfc(sf::st_point(c(as.numeric(long), as.numeric(lat))), crs = 4326)
  }
  if (isTRUE(required) && is.null(pt_geom)) {
    stop("Either pt_geom or lat and lon/long must be supplied.", call. = FALSE)
  }
  pt_geom
}

#' Pull soil profile by name using Alderman SSURGO/STATSGO logic
#'
#' @param soil_name Character string, name of the soil series (compname)
#' @param pt_geom sf object representing the point location (optional, for spatial proximity selection if multiple mukeys match)
#' @param lat Numeric, latitude (optional, if pt_geom is not provided)
#' @param long Numeric, longitude (optional, if pt_geom is not provided)
#' @param SSURGO Logical, search SSURGO source (legend areaname != 'United States')
#' @param STATSGO Logical, search STATSGO source (legend areaname = 'United States')
#' @param standardize_layers Logical, whether to aggregate horizons to standard 14 DSSAT layers
#' @param log_file Path to log file (optional)
#' @param profile_id Character, custom profile ID to use in the returned object (optional)
#' @return A profile list structure or NULL
#' @export
pull_profile_by_name_alderman <- function(soil_name, pt_geom = NULL, lat = NULL, long = NULL,
                                          SSURGO = TRUE, STATSGO = FALSE, standardize_layers = FALSE,
                                          log_file = NULL, profile_id = NULL, lon = NULL) {
  soil_helper_log(log_file, "INFO", "PULL_BY_NAME", paste("Pulling profile by name:", soil_name))

  pt_geom <- .alderman_point_geometry(pt_geom, lat, long, lon)

  comp_condition <- paste0("compname IN ", sql_in_from_values(soil_name))

  if (!SSURGO) {
    source_condition <- " AND lgd.areaname = 'United States'"
  } else if (!STATSGO) {
    source_condition <- " AND lgd.areaname != 'United States'"
  } else {
    source_condition <- ""
  }

  mukey_query <- paste0(
    "SELECT lgd.areaname AS area_name, compname AS soil_name, co.mukey AS mukey, cokey ",
    "FROM component co ",
    "INNER JOIN mapunit mu ON co.mukey = mu.mukey ",
    "INNER JOIN legend lgd ON mu.lkey = lgd.lkey ",
    "WHERE ", comp_condition, source_condition,
    " AND cokey IN (SELECT cokey FROM chorizon)"
  )

  mukey_out <- robust_SDA_query_alderman(mukey_query)
  if (is.null(mukey_out) || nrow(mukey_out) == 0) {
    soil_helper_log(log_file, "WARN", "PULL_BY_NAME", paste("No mukeys found for name", soil_name))
    return(NULL)
  }

  if (nrow(mukey_out) > 1 && !is.null(pt_geom)) {
    nearest_mukey <- filter_mukey_by_coord_alderman(mukey_out, pt_geom, soil_name)
    mukey_out <- mukey_out[mukey_out$mukey == nearest_mukey, , drop = FALSE]
  }

  comp_cokeys <- unique(na.omit(as.character(mukey_out$cokey)))
  comp_query <- paste0(
    "SELECT compname, cokey, mukey, COALESCE(comppct_r,'') AS comppct_r, ",
    "COALESCE(hydgrp,'') AS hydgrp, COALESCE(slope_r,'') AS slope_r, ",
    "COALESCE(drainagecl,'') AS drainage, COALESCE(albedodry_r,'') AS albedodry_r ",
    "FROM component WHERE cokey IN ", sql_in_from_values(comp_cokeys)
  )

  comp_tbl <- robust_SDA_query_alderman(comp_query)
  if (is.null(comp_tbl) || nrow(comp_tbl) == 0) {
    soil_helper_log(log_file, "WARN", "PULL_BY_NAME", "No component records found for candidate cokeys")
    return(NULL)
  }

  component_row <- choose_dominant_component(comp_tbl)
  horizon_tbl <- get_component_horizons(component_row$cokey[1], point_id = soil_name, log_file = log_file)
  if (is.null(horizon_tbl) || nrow(horizon_tbl) == 0) {
    soil_helper_log(log_file, "WARN", "PULL_BY_NAME", "No horizon records found for dominant component")
    return(NULL)
  }

  profile_lat <- if (!is.null(pt_geom)) as.numeric(sf::st_coordinates(pt_geom)[, 2]) else NA_real_
  profile_lon <- if (!is.null(pt_geom)) as.numeric(sf::st_coordinates(pt_geom)[, 1]) else NA_real_
  if (is.na(profile_lat) || is.na(profile_lon)) {
    profile_lat <- 39.0
    profile_lon <- -95.0
  }

  prof_id <- if (!is.null(profile_id)) profile_id else soil_name

  build_dssat_profile_from_component(
    component_row, horizon_tbl,
    point_id = prof_id,
    lat = profile_lat,
    lon = profile_lon,
    log_file = log_file,
    standardize_layers = standardize_layers
  )
}

#' Pull soil profile by coordinates using Alderman SSURGO/STATSGO logic
#'
#' @param pt_geom sf object representing the point location
#' @param lat Numeric, latitude (optional, if pt_geom is not provided)
#' @param long Numeric, longitude (optional, if pt_geom is not provided)
#' @param site Character, site name to use in the profile
#' @param SSURGO Logical, search SSURGO source (legend areaname != 'United States')
#' @param STATSGO Logical, search STATSGO source (legend areaname = 'United States')
#' @param standardize_layers Logical, whether to aggregate horizons to standard 14 DSSAT layers
#' @param log_file Path to log file (optional)
#' @return A profile list structure or NULL
#' @export
pull_profile_by_coords_alderman <- function(pt_geom = NULL, lat = NULL, long = NULL, site = "SITE",
                                            SSURGO = TRUE, STATSGO = FALSE, standardize_layers = FALSE,
                                            log_file = NULL, lon = NULL) {
  pt_geom <- .alderman_point_geometry(pt_geom, lat, long, lon, required = TRUE)

  profile_lat <- as.numeric(sf::st_coordinates(pt_geom)[, 2])
  profile_lon <- as.numeric(sf::st_coordinates(pt_geom)[, 1])

  soil_helper_log(log_file, "INFO", "PULL_BY_COORDS", sprintf("Pulling profile by coords: %f, %f", profile_lat, profile_lon))

  wkt <- sf::st_as_text(sf::st_geometry(pt_geom))

  if (!SSURGO) {
    source_condition <- " AND lgd.areaname = 'United States'"
  } else if (!STATSGO) {
    source_condition <- " AND lgd.areaname != 'United States'"
  } else {
    source_condition <- ""
  }

  mukey_query <- paste0(
    "SELECT lgd.areaname AS area_name, compname AS soil_name, co.mukey AS mukey, cokey ",
    "FROM component co ",
    "INNER JOIN mapunit mu ON co.mukey = mu.mukey ",
    "INNER JOIN legend lgd ON mu.lkey = lgd.lkey ",
    "WHERE mu.mukey IN (", .sda_point_mukey_sql(wkt, ssurgo = SSURGO, statsgo = STATSGO || !SSURGO),
    ")", source_condition,
    " AND cokey IN (SELECT cokey FROM chorizon)"
  )

  mukey_out <- robust_SDA_query_alderman(mukey_query)
  if (is.null(mukey_out) || nrow(mukey_out) == 0) {
    # Try fallback build
    soil_helper_log(log_file, "WARN", "PULL_BY_COORDS", "No components found with standard query; trying fallback")
    return(build_simple_fallback_profile(pt_geom, site, profile_lat, profile_lon, comp_tbl = NULL, log_file = log_file, STATSGO = STATSGO))
  }

  comp_cokeys <- unique(na.omit(as.character(mukey_out$cokey)))
  comp_query <- paste0(
    "SELECT compname, cokey, mukey, COALESCE(comppct_r,'') AS comppct_r, ",
    "COALESCE(hydgrp,'') AS hydgrp, COALESCE(slope_r,'') AS slope_r, ",
    "COALESCE(drainagecl,'') AS drainage, COALESCE(albedodry_r,'') AS albedodry_r ",
    "FROM component WHERE cokey IN ", sql_in_from_values(comp_cokeys)
  )

  comp_tbl <- robust_SDA_query_alderman(comp_query)
  if (is.null(comp_tbl) || nrow(comp_tbl) == 0) {
    return(build_simple_fallback_profile(pt_geom, site, profile_lat, profile_lon, comp_tbl = NULL, log_file = log_file, STATSGO = STATSGO))
  }

  component_row <- choose_dominant_component(comp_tbl)
  horizon_tbl <- get_component_horizons(component_row$cokey[1], point_id = site, log_file = log_file)

  profile <- NULL
  if (!is.null(horizon_tbl) && nrow(horizon_tbl) > 0) {
    profile <- build_dssat_profile_from_component(
      component_row, horizon_tbl,
      point_id = site,
      lat = profile_lat,
      lon = profile_lon,
      log_file = log_file,
      standardize_layers = standardize_layers
    )
  }

  if (is.null(profile)) {
    profile <- build_simple_fallback_profile(pt_geom, site, profile_lat, profile_lon, comp_tbl, log_file = log_file, STATSGO = STATSGO)
  }

  profile
}
