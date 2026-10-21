process_soils_slga <- function(grid_points, slga_raster_dir, output_csv_path,
                               output_sol_dir, id_col = "ID",
                               lat_col = "LAT", long_col = "LONG",
                               depth_specs = NULL,
                               source_name = "Soil and Landscape Grid of Australia",
                               source_tag = "SLGA local rasters", soc_units = "percent",
                               bulk_density_units = "g/cm3") {
  provider_prepare_output(output_sol_dir, "process_soils_slga")
  if (!dir.exists(slga_raster_dir)) stop(sprintf("SLGA raster directory not found: %s", slga_raster_dir))
  if (is.null(depth_specs)) depth_specs <- SOIL_RASTER_DEPTHS
  pts <- sf::st_transform(grid_points, 4326)
  ids <- as.character(sf::st_drop_geometry(pts)[[id_col]])
  xy <- sf::st_coordinates(pts); lats <- xy[, 2]; lons <- xy[, 1]
  pts_vect <- terra::vect(pts)
  rows <- list()
  for (j in seq_len(nrow(depth_specs))) {
    d <- depth_specs[j, ]
    sand <- soil_sample_raster(soil_find_raster(slga_raster_dir, "sand", d$token), pts_vect)
    clay <- soil_sample_raster(soil_find_raster(slga_raster_dir, "clay", d$token), pts_vect)
    silt_p <- soil_find_raster(slga_raster_dir, "silt", d$token)
    silt <- if (!is.na(silt_p)) soil_sample_raster(silt_p, pts_vect) else 100 - sand - clay
    bd_path <- soil_find_raster(slga_raster_dir, "bulk", d$token)
    if (is.na(bd_path)) bd_path <- soil_find_raster(slga_raster_dir, "bd", d$token)
    bd <- soil_sample_raster(bd_path, pts_vect)
    bd_scales <- c("g/cm3" = 1, "cg/cm3" = .01, "kg/m3" = .001)
    if (!bulk_density_units %in% names(bd_scales)) stop("Unsupported bulk-density units")
    bd <- bd * bd_scales[[bulk_density_units]]
    soc_path <- soil_find_raster(slga_raster_dir, c("organic", "carbon"), d$token)
    if (is.na(soc_path)) soc_path <- soil_find_raster(slga_raster_dir, "soc", d$token)
    soc <- soil_sample_raster(soc_path, pts_vect)
    if (!soc_units %in% c("percent", "g/kg")) stop("soc_units must be percent or g/kg")
    soc_pct <- if (soc_units == "g/kg") soc / 10 else soc
    rows[[j]] <- data.frame(ID = ids, latitude = lats, longitude = lons,
                            depth_bottom = d$bottom, depth_center = d$center,
                            sand = sand, clay = clay, silt = silt,
                            bdod = bd, soc_pct = soc_pct, cfvo = 0)
  }
  df <- soil_complete_profiles(do.call(rbind, rows), depth_specs$bottom,
    c("sand", "clay", "bdod", "soc_pct"), "SLGA")
  ids <- unique(df$ID)
  df <- soil_add_physics(df)
  soil_write_profiles(df, output_sol_dir, source_name, source_tag)
  soil_write_mapping(ids, output_csv_path)
}
