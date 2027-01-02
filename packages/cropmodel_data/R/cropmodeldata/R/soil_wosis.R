process_soils_wosis <- function(grid_points, wosis_profile_csv, output_csv_path,
                                output_sol_dir, id_col = "ID",
                                lat_col = "LAT", long_col = "LONG", max_distance_km = 100) {
  provider_prepare_output(output_sol_dir, "process_soils_wosis")
  if (!file.exists(wosis_profile_csv)) stop(wosis_profile_csv)
  src <- utils::read.csv(wosis_profile_csv, stringsAsFactors = FALSE)
  req <- c("profile_id", "latitude", "longitude", "depth_bottom", "sand", "clay", "silt", "bdod", "soc_pct")
  miss <- setdiff(req, names(src))
  if (length(miss)) stop(sprintf("WoSIS processed CSV missing columns: %s", paste(miss, collapse = ", ")))
  if (!nrow(src) || any(!is.finite(as.matrix(src[, c("latitude", "longitude")])))) stop("WoSIS requires finite source profile coordinates")
  pts <- sf::st_transform(grid_points, 4326)
  ids <- as.character(sf::st_drop_geometry(pts)[[id_col]])
  heads <- src[!duplicated(src$profile_id), ]
  src_sf <- sf::st_as_sf(heads, coords = c("longitude", "latitude"), crs = 4326, remove = FALSE)
  nearest <- sf::st_nearest_feature(pts, src_sf)
  distance_km <- as.numeric(sf::st_distance(pts, src_sf[nearest, ], by_element = TRUE))/1000
  if (!is.finite(max_distance_km) || max_distance_km <= 0) stop("max_distance_km must be finite and positive")
  near <- is.finite(distance_km) & distance_km <= max_distance_km
  if (!all(near)) {
    message(sprintf("%d of %d points have no source profile within %g km and get no soil.",
                    sum(!near), length(ids), max_distance_km))
    for (pid in ids[!near])
      record_provider_outcome(output_sol_dir, pid, "no_data", "Nearest WoSIS profile exceeds max_distance_km")
  }
  if (!any(near)) stop("Nearest WoSIS profile exceeds max_distance_km for every point; no soil written")
  layers <- split(src, src$profile_id)
  rows <- lapply(which(near), function(i) {
    sub <- layers[[as.character(heads$profile_id[nearest[i]])]]
    sub$ID <- ids[i]
    sub <- sub[order(sub$depth_bottom), ]
    if (!"depth_center" %in% names(sub)) {
      tops <- if ("depth_top" %in% names(sub)) sub$depth_top else c(0, head(sub$depth_bottom, -1))
      # Overlapping horizons give no centre, and the .SOL writer then skips the point.
      ordered <- isTRUE(all(sub$depth_bottom > tops))
      sub$depth_center <- if (ordered) (tops + sub$depth_bottom)/2 else NA_real_
    }
    if (!"cfvo" %in% names(sub)) sub$cfvo <- 0
    sub
  })
  written <- soil_publish_profiles(do.call(rbind, rows), soil_add_physics, output_sol_dir, output_csv_path,
                                   "WoSIS", "WoSIS processed point profiles", "nearest processed profile")
  matches <- data.frame(ID = ids, profile_id = heads$profile_id[nearest], distance_km = distance_km)
  utils::write.csv(matches[matches$ID %in% written, ], paste0(output_csv_path, ".provenance.csv"), row.names = FALSE)
}
