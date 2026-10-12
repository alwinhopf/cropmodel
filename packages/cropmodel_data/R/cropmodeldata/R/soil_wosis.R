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
  if (!is.finite(max_distance_km) || max_distance_km <= 0 || any(!is.finite(distance_km)) || any(distance_km > max_distance_km)) stop("Nearest WoSIS profile exceeds max_distance_km")
  rows <- list()
  for (i in seq_along(ids)) {
    sid <- heads$profile_id[nearest[i]]
    sub <- src[src$profile_id == sid, , drop = FALSE]
    sub$ID <- ids[i]
    sub <- sub[order(sub$depth_bottom), ]
    if (!"depth_center" %in% names(sub)) {
      tops <- if ("depth_top" %in% names(sub)) sub$depth_top else c(0, head(sub$depth_bottom, -1))
      if (any(sub$depth_bottom <= tops)) stop("Invalid WoSIS horizon depths")
      sub$depth_center <- (tops + sub$depth_bottom)/2
    }
    if (!"cfvo" %in% names(sub)) sub$cfvo <- 0
    rows[[i]] <- sub
  }
  df <- do.call(rbind, rows)
  df <- soil_add_physics(df)
  utils::write.csv(data.frame(ID = ids, profile_id = heads$profile_id[nearest], distance_km = distance_km), paste0(output_csv_path, ".provenance.csv"), row.names = FALSE)
  soil_write_mapping(ids, output_csv_path)
  soil_write_profiles(df, output_sol_dir, "WoSIS processed point profiles", "nearest processed profile")
}
