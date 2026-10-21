# Internal helpers for local-raster soil sources.

SOIL_RASTER_DEPTHS <- data.frame(
  token = c("0_5", "5_15", "15_30", "30_60", "60_100", "100_200"),
  bottom = c(5, 15, 30, 60, 100, 200),
  center = c(2.5, 10, 22.5, 45, 80, 150)
)

soil_find_raster <- function(root, tokens, depth_token = NULL) {
  files <- list.files(root, pattern = "\\.(tif|tiff|vrt)$", full.names = TRUE,
                      recursive = TRUE, ignore.case = TRUE)
  base <- tolower(basename(files))
  # Match literal property tokens, not substrings (sat must not select ksat).
  hit <- Reduce(`&`, lapply(tolower(tokens), function(t)
    grepl(paste0("(^|[^a-z0-9])\\Q", t, "\\E($|[^a-z0-9])"), base, perl = TRUE)))
  if (!is.null(depth_token)) {
    depth_pattern <- paste0("(^|[^a-z0-9])", gsub("_", "[_-]", tolower(depth_token), fixed = TRUE), "(cm)?($|[^a-z0-9])")
    hit <- hit & grepl(depth_pattern, base)
  }
  if (sum(hit) > 1L) stop("Ambiguous soil rasters: ", paste(files[hit], collapse = ", "))
  if (any(hit)) files[which(hit)[1]] else NA_character_
}

soil_sample_raster <- function(path, pts_vect, scale = 1) {
  if (is.na(path) || !file.exists(path)) return(rep(NA_real_, nrow(pts_vect)))
  r <- terra::rast(path)
  if (!nzchar(terra::crs(r))) stop("Soil raster has no CRS: ", path)
  pts <- terra::project(pts_vect, terra::crs(r))
  vals <- as.numeric(terra::extract(r, pts, ID = FALSE)[, 1])
  vals * scale
}

soil_complete_profiles <- function(df, expected_depths, required, source_name) {
  for (column in union(required, "depth_bottom"))
    df[[column]] <- suppressWarnings(as.numeric(as.character(df[[column]])))
  accepted <- character()
  for (pid in unique(df$ID)) {
    profile <- df[df$ID == pid, , drop = FALSE]
    if (identical(sort(profile$depth_bottom, na.last = TRUE), sort(as.numeric(expected_depths))) &&
        all(is.finite(as.matrix(profile[, required, drop = FALSE])))) {
      accepted <- c(accepted, pid)
    } else warning(source_name, " point ", pid, ": incomplete profile; missing required layers/properties")
  }
  if (!length(accepted)) stop("No complete ", source_name, " profiles; missing required layers/properties")
  df[df$ID %in% accepted, , drop = FALSE]
}

soil_texture_to_pct <- function(cls) {
  table <- rbind(c(92,5,3), c(82,12,6), c(65,25,10), c(43,39,18),
                 c(20,65,15), c(10,80,10), c(52,7,41), c(45,15,40),
                 c(32,34,34), c(20,40,40), c(10,34,56), c(22,20,58))
  if (is.na(cls)) return(c(NA_real_, NA_real_, NA_real_))
  idx <- as.integer(round(cls))
  if (idx < 1 || idx > nrow(table)) return(c(NA_real_, NA_real_, NA_real_))
  table[idx, ]
}

soil_write_mapping <- function(ids, output_csv_path) {
  stage <- tempfile(".mapping-", tmpdir = dirname(output_csv_path))
  on.exit(unlink(stage), add = TRUE)
  utils::write.csv(data.frame(ID = ids, SOIL_ID = ids), stage, row.names = FALSE)
  if (!file.rename(stage, output_csv_path)) stop("Soil mapping publication failed")
}

soil_write_profiles <- function(df, output_sol_dir, source_name, source_tag) {
  for (uid in unique(df$ID)) {
    format_dssat_sol_file(df[df$ID == uid, , drop = FALSE], output_sol_dir,
                          source_name = source_name, source_tag = source_tag)
  }
}

soil_add_physics <- function(df) {
  soil_resolve_frame(df)
}
