# Native R twin of env_sampling.py: PCA + feature-space k-means stratified sampling.

.canonical_pca <- function(z_fit, pca_variance, max_pcs = 6L) {
  mean_z <- colMeans(z_fit)
  centered <- sweep(z_fit, 2L, mean_z, "-")
  sv <- svd(centered)
  singular <- sv$d
  vt <- t(sv$v)
  total_var <- sum(singular^2)
  if (total_var <= 0) {
    return(list(mean_z = mean_z, vt_k = vt[1L, , drop = FALSE], evr = 1.0, n_pcs = 1L))
  }
  evr <- (singular^2) / total_var
  for (idx in seq_len(nrow(vt))) {
    row <- vt[idx, ]
    max_pos <- which.max(abs(row))
    if (row[max_pos] < 0) {
      vt[idx, ] <- -row
    }
  }
  cum <- cumsum(evr)
  n_pcs <- which(cum >= (pca_variance - 1e-12))[1L]
  if (is.na(n_pcs)) n_pcs <- length(evr)
  n_pcs <- max(1L, min(as.integer(n_pcs), nrow(vt), as.integer(max_pcs)))
  list(
    mean_z = mean_z,
    vt_k = vt[seq_len(n_pcs), , drop = FALSE],
    evr = evr[seq_len(n_pcs)],
    n_pcs = n_pcs
  )
}

.allocate_env_samples <- function(counts, spreads, total_samples, allocation) {
  h_count <- length(counts)
  total_pop <- sum(counts)
  target <- min(as.integer(total_samples), total_pop)
  if (target < h_count) {
    stop(sprintf("total_samples (%d) must be at least the number of strata (%d)", total_samples, h_count))
  }
  min_each <- pmin(2L, counts)
  if (sum(min_each) > target) {
    min_each <- rep(1L, h_count)
  }

  if (allocation == "proportional") {
    scores <- as.numeric(counts)
  } else if (allocation == "neyman") {
    scores <- as.numeric(counts) * pmax(as.numeric(spreads), 1e-6)
  } else {
    stop("Unknown allocation method: ", allocation)
  }
  if (sum(scores) <= 0) {
    scores <- rep(1.0, h_count)
  }

  n_alloc <- as.integer(min_each)
  remaining <- target - sum(n_alloc)
  if (remaining <= 0L) {
    return(n_alloc)
  }

  while (remaining > 0L) {
    capacities <- counts - n_alloc
    active <- which(capacities > 0L)
    if (!length(active)) break
    active_scores <- scores[active]
    if (sum(active_scores) <= 0) active_scores <- rep(1.0, length(active))
    raw <- remaining * active_scores / sum(active_scores)
    floored <- as.integer(floor(raw))
    added <- 0L
    for (pos in seq_along(active)) {
      idx <- active[pos]
      take <- min(floored[pos], capacities[idx])
      n_alloc[idx] <- n_alloc[idx] + take
      added <- added + take
    }
    remaining <- remaining - added
    if (remaining == 0L) break
    rem <- raw - floored
    ord <- active[order(-rem, active)]
    progressed <- FALSE
    for (idx in ord) {
      if (remaining == 0L) break
      if (n_alloc[idx] < counts[idx]) {
        n_alloc[idx] <- n_alloc[idx] + 1L
        remaining <- remaining - 1L
        progressed <- TRUE
      }
    }
    if (!progressed) break
  }
  n_alloc
}

select_env_stratified_samples <- function(
    xy,
    features,
    strata = 3L,
    mode = "medoid",
    samples_per_stratum = 1L,
    total_samples = NULL,
    allocation = "proportional",
    seed = 42L,
    pca_variance = 0.95,
    block_weights = NULL,
    min_stratum_frac = 0.05,
    fit_max_pixels = 50000L,
    return_info = FALSE) {
  xy <- as.matrix(xy)
  storage.mode(xy) <- "double"
  feats <- as.matrix(features)
  storage.mode(feats) <- "double"
  n_pts <- nrow(xy)
  if (!n_pts || ncol(xy) != 2L || any(!is.finite(xy))) {
    stop("Finite nonempty cropland coordinates required")
  }
  if (nrow(feats) != n_pts || ncol(feats) < 1L) {
    stop("features must have shape (N, P) matching xy")
  }
  if (!is.finite(strata) || strata != as.integer(strata) || strata < 1L || strata > 256L) {
    stop("strata must be an integer in 1..256")
  }
  if (!mode %in% c("medoid", "stratified_random")) {
    stop("Unknown mode: ", mode)
  }
  if (!allocation %in% c("proportional", "neyman")) {
    stop("Unknown allocation: ", allocation)
  }
  if (!is.finite(pca_variance) || pca_variance <= 0 || pca_variance > 1.0) {
    stop("pca_variance must be in (0, 1]")
  }
  if (!is.finite(min_stratum_frac) || min_stratum_frac < 0 || min_stratum_frac >= 1.0) {
    stop("min_stratum_frac must be in [0, 1)")
  }
  if (as.integer(samples_per_stratum) < 1L) {
    stop("samples_per_stratum must be >= 1")
  }

  bw <- NULL
  if (!is.null(block_weights)) {
    bw <- as.numeric(block_weights)
    if (length(bw) != ncol(feats) || any(!is.finite(bw)) || any(bw < 0) || sum(bw) <= 0) {
      stop("block_weights must be non-negative finite weights of length P with positive sum")
    }
  }

  canon_order <- order(xy[, 1L], xy[, 2L])
  xy_c <- xy[canon_order, , drop = FALSE]
  feats_c <- feats[canon_order, , drop = FALSE]

  finite_mask <- apply(feats_c, 1L, function(r) all(is.finite(r)))
  if (!any(finite_mask)) {
    stop("All covariate feature rows contain non-finite values")
  }
  env_valid_frac <- mean(finite_mask)
  finite_idx <- which(finite_mask)
  feats_fin <- feats_c[finite_idx, , drop = FALSE]

  if (length(finite_idx) > as.integer(fit_max_pixels)) {
    fit_pos <- as.integer(round(seq(1L, length(finite_idx), length.out = as.integer(fit_max_pixels))))
  } else {
    fit_pos <- seq_len(length(finite_idx))
  }
  feats_fit <- feats_fin[fit_pos, , drop = FALSE]

  col_mean <- colMeans(feats_fit)
  col_std <- apply(feats_fit, 2L, function(v) sqrt(mean((v - mean(v))^2)))
  active <- col_std > 1e-12
  if (!is.null(bw)) {
    active <- active & (bw > 0)
  }

  if (!any(active)) {
    pc_fin <- matrix(0.0, nrow = length(finite_idx), ncol = 1L)
    labels_c <- rep(1L, n_pts)
    n_pcs <- 1L
    evr <- 1.0
  } else {
    z_fin <- sweep(sweep(feats_fin[, active, drop = FALSE], 2L, col_mean[active], "-"), 2L, col_std[active], "/")
    if (!is.null(bw)) {
      z_fin <- sweep(z_fin, 2L, sqrt(bw[active]), "*")
    }
    z_fit <- z_fin[fit_pos, , drop = FALSE]
    pca_res <- .canonical_pca(z_fit, pca_variance)
    mean_z <- pca_res$mean_z
    vt_k <- pca_res$vt_k
    evr <- pca_res$evr
    n_pcs <- pca_res$n_pcs

    pc_fin <- sweep(z_fin, 2L, mean_z, "-") %*% t(vt_k)
    pc_fit <- pc_fin[fit_pos, , drop = FALSE]

    unique_fit <- unique(round(pc_fit, 9L))
    k_target <- min(as.integer(strata), nrow(unique_fit))
    if (k_target <= 1L) {
      labels_fin <- rep(1L, length(finite_idx))
    } else {
      set.seed(as.integer(seed))
      km <- stats::kmeans(pc_fit, centers = k_target, nstart = 10L, iter.max = 100L)
      centers <- km$centers
      # Nearest centroid in Euclidean PC space
      labels_fin <- vapply(seq_len(nrow(pc_fin)), function(i) {
        d2 <- rowSums(sweep(centers, 2L, pc_fin[i, ], "-")^2)
        which.min(d2)
      }, integer(1L))

      repeat {
        uniq <- sort(unique(labels_fin))
        if (length(uniq) <= 1L) break
        counts_arr <- vapply(uniq, function(u) sum(labels_fin == u), integer(1L))
        fracs <- counts_arr / length(labels_fin)
        min_pos <- which.min(fracs)
        if (fracs[min_pos] >= min_stratum_frac) break
        small_lbl <- uniq[min_pos]
        other_lbls <- uniq[uniq != small_lbl]
        small_center <- colMeans(pc_fin[labels_fin == small_lbl, , drop = FALSE])
        other_centers <- t(vapply(other_lbls, function(lbl) colMeans(pc_fin[labels_fin == lbl, , drop = FALSE]), numeric(n_pcs)))
        if (n_pcs == 1L) other_centers <- matrix(other_centers, ncol = 1L)
        dists <- rowSums(sweep(other_centers, 2L, small_center, "-")^2)
        target_lbl <- other_lbls[which.min(dists)]
        labels_fin[labels_fin == small_lbl] <- target_lbl
      }
    }

    if (all(finite_mask)) {
      labels_c <- labels_fin
    } else {
      fin_xy <- xy_c[finite_idx, , drop = FALSE]
      nonfin_idx <- which(!finite_mask)
      labels_c <- integer(n_pts)
      labels_c[finite_idx] <- labels_fin
      for (ni in nonfin_idx) {
        d2xy <- rowSums(sweep(fin_xy, 2L, xy_c[ni, ], "-")^2)
        labels_c[ni] <- labels_fin[which.min(d2xy)]
      }
    }
  }

  raw_labels <- sort(unique(labels_c))
  fin_lookup <- rep(NA_integer_, n_pts)
  fin_lookup[finite_idx] <- seq_along(finite_idx)
  centroids <- list()
  for (lbl in raw_labels) {
    members <- which(labels_c == lbl)
    fm <- fin_lookup[members]
    fm <- fm[!is.na(fm)]
    if (length(fm)) {
      centroids[[as.character(lbl)]] <- colMeans(pc_fin[fm, , drop = FALSE])
    } else {
      centroids[[as.character(lbl)]] <- rep(0.0, n_pcs)
    }
  }
  cent_mat <- do.call(rbind, lapply(raw_labels, function(lbl) round(centroids[[as.character(lbl)]], 12L)))
  ord_idx <- do.call(order, lapply(seq_len(ncol(cent_mat)), function(j) cent_mat[, j]))
  ordered_raw <- raw_labels[ord_idx]

  stratum_groups <- list()
  stratum_spreads <- numeric(length(ordered_raw))
  for (new_id in seq_along(ordered_raw)) {
    lbl <- ordered_raw[new_id]
    members <- which(labels_c == lbl)
    fm <- fin_lookup[members]
    fm <- fm[!is.na(fm)]
    c_vec <- centroids[[as.character(lbl)]]
    spread <- 0.0
    if (length(fm)) {
      d2_fin <- rowSums(sweep(pc_fin[fm, , drop = FALSE], 2L, c_vec, "-")^2)
      spread <- sqrt(mean(d2_fin))
    }
    stratum_groups[[new_id]] <- list(id = new_id, members = members, fin_pos = fm, center = c_vec)
    stratum_spreads[new_id] <- spread
  }

  if (mode == "stratified_random") {
    pop_counts <- vapply(stratum_groups, function(g) length(g$members), integer(1L))
    if (!is.null(total_samples)) {
      nh_list <- .allocate_env_samples(pop_counts, stratum_spreads, as.integer(total_samples), allocation)
    } else {
      nh_list <- pmin(pop_counts, as.integer(samples_per_stratum))
    }
  } else {
    nh_list <- rep(1L, length(stratum_groups))
  }

  set.seed(as.integer(seed))
  selected <- list()
  for (gi in seq_along(stratum_groups)) {
    grp <- stratum_groups[[gi]]
    stratum_id <- grp$id
    members <- grp$members
    fm <- grp$fin_pos
    c_vec <- grp$center
    n_h <- nh_list[gi]
    stratum_weight <- length(members) / n_pts
    if (mode == "medoid") {
      if (length(fm)) {
        fin_canon <- finite_idx[fm]
        d2 <- rowSums(sweep(pc_fin[fm, , drop = FALSE], 2L, c_vec, "-")^2)
        min_d2 <- min(d2)
        ties <- fin_canon[abs(d2 - min_d2) <= 1e-12]
        chosen_c <- ties[1L]
        pc_dist <- sqrt(min_d2)
      } else {
        centre_xy <- colMeans(xy_c[members, , drop = FALSE])
        d2_xy <- rowSums(sweep(xy_c[members, , drop = FALSE], 2L, centre_xy, "-")^2)
        min_xy <- min(d2_xy)
        ties <- members[abs(d2_xy - min_xy) <= 1e-12]
        chosen_c <- ties[1L]
        pc_dist <- 0.0
      }
      selected[[length(selected) + 1L]] <- list(
        index = canon_order[chosen_c],
        weight = stratum_weight,
        stratum = stratum_id,
        stratum_n = 1L,
        stratum_weight = stratum_weight,
        pc_dist = pc_dist
      )
    } else {
      picks <- sort(sample(members, size = n_h, replace = FALSE))
      pt_wt <- stratum_weight / n_h
      for (chosen_c in picks) {
        pos_in_fin <- fin_lookup[chosen_c]
        pc_dist <- if (!is.na(pos_in_fin)) sqrt(sum((pc_fin[pos_in_fin, ] - c_vec)^2)) else 0.0
        selected[[length(selected) + 1L]] <- list(
          index = canon_order[chosen_c],
          weight = pt_wt,
          stratum = stratum_id,
          stratum_n = as.integer(n_h),
          stratum_weight = stratum_weight,
          pc_dist = pc_dist
        )
      }
    }
  }

  if (!return_info) {
    return(selected)
  }
  stratum_counts <- setNames(vapply(stratum_groups, function(g) length(g$members), integer(1L)), as.character(seq_along(stratum_groups)))
  stratum_weights <- setNames(vapply(stratum_groups, function(g) length(g$members) / n_pts, numeric(1L)), as.character(seq_along(stratum_groups)))
  info <- list(
    k_requested = as.integer(strata),
    k_actual = length(stratum_groups),
    n_pcs = as.integer(n_pcs),
    explained_variance_ratio = as.numeric(evr),
    env_valid_frac = as.numeric(env_valid_frac),
    stratum_weights = stratum_weights,
    stratum_counts = stratum_counts
  )
  list(selected = selected, info = info)
}

stratified_mean_and_se <- function(values, stratum_ids, stratum_weights) {
  vals <- as.numeric(values)
  sids <- as.character(stratum_ids)
  if (!length(vals) || length(vals) != length(sids)) {
    stop("Nonempty aligned values and stratum_ids required")
  }
  if (is.list(stratum_weights) || (!is.null(names(stratum_weights)) && length(names(stratum_weights)) > 0L)) {
    w_map <- as.list(stratum_weights)
  } else {
    sw <- as.numeric(stratum_weights)
    if (length(sw) != length(vals)) {
      stop("stratum_weights length must match values")
    }
    w_map <- list()
    for (i in seq_along(sids)) {
      k <- sids[i]
      if (!is.null(w_map[[k]]) && abs(w_map[[k]] - sw[i]) > max(1e-6 * abs(sw[i]), 1e-9)) {
        stop("Inconsistent stratum weight for stratum ", k)
      }
      w_map[[k]] <- sw[i]
    }
  }

  unique_strata <- unique(sids)
  w_sum <- sum(vapply(unique_strata, function(k) as.numeric(w_map[[k]]), numeric(1L)))
  if (w_sum <= 0) stop("Total stratum weight must be positive")

  mean_est <- 0.0
  var_est <- 0.0
  se_valid <- TRUE
  per_stratum <- list()
  for (sid in unique_strata) {
    y_h <- vals[sids == sid]
    y_h <- y_h[is.finite(y_h)]
    n_h <- length(y_h)
    if (n_h == 0L) stop("Stratum ", sid, " has no finite observations")
    w_h <- as.numeric(w_map[[sid]]) / w_sum
    y_bar <- mean(y_h)
    mean_est <- mean_est + w_h * y_bar
    if (n_h >= 2L) {
      s2_h <- stats::var(y_h)
      var_est <- var_est + (w_h^2) * (s2_h / n_h)
      sd_h <- sqrt(s2_h)
    } else {
      se_valid <- FALSE
      sd_h <- NaN
    }
    per_stratum[[sid]] <- list(n_h = n_h, weight = w_h, mean = y_bar, sd = sd_h)
  }
  se_est <- if (se_valid) sqrt(var_est) else NaN
  list(mean = mean_est, se = se_est, strata = per_stratum)
}

.validate_equal_area_crs <- function(metric, cell_crs) {
  if (sf::st_is_longlat(metric) || !sf::st_crs(metric)$units_gdal %in% c("metre", "meter", "m")) {
    stop("sampling_cell_crs must be a metric equal-area projection")
  }
  if (!grepl("Equal Area|Equal_Area|Equal Earth|Mollweide|Sinusoidal", sf::st_crs(metric)$wkt, ignore.case = TRUE)) {
    stop("sampling_cell_crs must be an equal-area projection")
  }
}

build_env_stratified_grid <- function(
    points,
    cropland_raster,
    covariate_raster,
    grid_spacing_m,
    classes,
    strata = 3L,
    mode = "medoid",
    samples_per_stratum = 1L,
    total_samples = NULL,
    allocation = "proportional",
    seed = 42L,
    pca_variance = 0.95,
    block_weights = NULL,
    min_stratum_frac = 0.05,
    min_fraction = 0.0,
    boundary = NULL,
    clip_to_boundary = TRUE,
    cell_crs = "EPSG:5070",
    id_col = "ID",
    output_path = NULL,
    mask_year = 2024L) {
  if (!is.finite(min_fraction) || min_fraction < 0 || min_fraction > 1 || grid_spacing_m <= 0 || !length(classes)) {
    stop("Invalid cell size, fraction or cropland classes")
  }
  if (!mode %in% c("medoid", "stratified_random")) {
    stop("Unknown env sampling mode: ", mode)
  }
  metric <- sf::st_transform(points, cell_crs)
  if ("BND_MODE" %in% names(points) && any(points$BND_MODE == "cell_intersection")) {
    if (!all(points$BND_MODE == "cell_intersection") || !"GRID_CRS" %in% names(points) ||
        !all(vapply(unique(points$GRID_CRS), function(value) isTRUE(sf::st_crs(value) == sf::st_crs(cell_crs)), logical(1L)))) {
      stop("Intersection grid cell CRS must match sampling_cell_crs")
    }
  }
  .validate_equal_area_crs(metric, cell_crs)

  domain <- NULL
  if (clip_to_boundary) {
    if (is.null(boundary) || !nrow(boundary)) stop("Boundary required when clip_to_boundary is true")
    domain <- sf::st_union(sf::st_transform(boundary, cell_crs))
  }

  r_crop <- terra::rast(cropland_raster)[[1L]]
  r_cov <- terra::rast(covariate_raster)
  if (!nzchar(terra::crs(r_crop)) || terra::is.lonlat(r_crop)) stop("Cropland raster requires a projected metric CRS")
  if (!nzchar(terra::crs(r_cov))) stop("Covariate raster requires a defined CRS")

  method_name <- if (mode == "medoid") "env_kmeans_medoid" else "env_kmeans_random"
  id_stride <- max(as.integer(strata) * as.integer(samples_per_stratum), as.integer(ifelse(is.null(total_samples), 0L, total_samples)), 1L)

  records <- list(); cells <- list(); support_rows <- list(); cell_env_stats <- list()
  half <- grid_spacing_m / 2.0
  metric <- metric[order(as.character(metric[[id_col]])), ]

  for (i in seq_len(nrow(metric))) {
    row <- metric[i, ]; ident <- as.character(row[[id_col]]); anchor <- sf::st_coordinates(row)[1L, ]
    x <- anchor[1L]; y <- anchor[2L]
    cell <- sf::st_sfc(sf::st_polygon(list(matrix(c(x - half, y - half, x + half, y - half, x + half, y + half, x - half, y + half, x - half, y - half), ncol = 2L, byrow = TRUE))), crs = cell_crs)
    if (!is.null(domain)) cell <- suppressWarnings(sf::st_intersection(cell, domain))
    if (!length(cell) || all(sf::st_is_empty(cell))) next
    cell <- sf::st_union(cell); area_ha <- as.numeric(sf::st_area(cell)) / 10000.0
    raster_cell <- sf::st_transform(cell, terra::crs(r_crop)); v <- terra::vect(raster_cell)
    cropped <- tryCatch(terra::crop(r_crop, v, snap = "out"), error = function(e) NULL)
    crop_xy <- matrix(numeric(), ncol = 2L); frac <- 0.0; known <- 0.0
    if (!is.null(cropped)) {
      inside_r <- terra::rasterize(v, terra::rast(cropped), field = 1L, background = NA, touches = FALSE)
      inside <- !is.na(terra::values(inside_r, mat = FALSE))
      vals <- terra::values(cropped, mat = FALSE)
      valid <- inside & !is.na(vals); crop <- valid & (vals %in% classes)
      denominator <- max(sum(inside), as.numeric(sf::st_area(raster_cell)) / prod(terra::res(cropped)))
      if (denominator > 0) { frac <- sum(crop) / denominator; known <- sum(valid) / denominator }
      if (any(crop)) {
        xy <- terra::xyFromCell(cropped, which(crop))
        crop_xy <- sf::sf_project(from = terra::crs(r_crop), to = sf::st_crs(cell_crs)$wkt, pts = xy)
      }
    }
    crop_ha <- area_ha * frac
    eligible <- nrow(crop_xy) > 0L && frac > 0 && frac >= min_fraction
    cells[[length(cells) + 1L]] <- sf::st_sf(cell_id = ident, cell_ha = area_ha, cell_crop = crop_ha, known_frac = known, retained = as.integer(eligible), geometry = cell)
    if (!eligible) next

    cov_pts <- sf::sf_project(from = sf::st_crs(cell_crs)$wkt, to = terra::crs(r_cov), pts = crop_xy)
    ext_df <- terra::extract(r_cov, cov_pts, method = "simple")
    if ("ID" %in% colnames(ext_df)) ext_df <- ext_df[, setdiff(colnames(ext_df), "ID"), drop = FALSE]
    features <- as.matrix(ext_df)
    sel_res <- select_env_stratified_samples(
      crop_xy, features, strata = strata, mode = mode,
      samples_per_stratum = samples_per_stratum, total_samples = total_samples,
      allocation = allocation, seed = seed, pca_variance = pca_variance,
      block_weights = block_weights, min_stratum_frac = min_stratum_frac,
      return_info = TRUE
    )
    chosen <- sel_res$selected
    cell_env_stats[[length(cell_env_stats) + 1L]] <- c(list(cell_id = ident), sel_res$info)
    orig <- sf::st_coordinates(sf::st_transform(row, 4326))[1L, ]

    if (!grepl("^[0-9]+$", ident) || as.numeric(ident) * id_stride + length(chosen) > 99999999) {
      stop("Stratified DSSAT IDs exceed eight digits or cell ID is nonnumeric")
    }

    for (seq_idx in seq_along(chosen)) {
      item <- chosen[[seq_idx]]
      sample_id <- sprintf("%08d", as.integer(as.numeric(ident) * id_stride + seq_idx))
      target <- crop_xy[item$index, ]
      rec <- row; rec[[id_col]] <- sample_id
      sf::st_geometry(rec) <- sf::st_sfc(sf::st_point(as.numeric(target)), crs = cell_crs)
      ll <- sf::st_coordinates(sf::st_transform(rec, 4326))[1L, ]
      rec$cell_id <- ident; rec$samp_meth <- method_name; rec$samp_ver <- "env-sampling-v1"
      rec$stratum <- as.integer(item$stratum); rec$strat_n <- as.integer(item$stratum_n)
      rec$strat_wt <- as.numeric(item$stratum_weight); rec$sample_n <- length(chosen)
      rec$weight_ha <- crop_ha * as.numeric(item$weight); rec$cell_crop <- crop_ha
      rec$crop_ha <- crop_ha * as.numeric(item$weight); rec$cell_ha <- area_ha
      rec$full_ha <- grid_spacing_m^2 / 10000.0; rec$crop_frac <- frac; rec$crop_pct <- 100.0 * frac
      rec$known_frac <- known; rec$orig_lon <- orig[1L]; rec$orig_lat <- orig[2L]
      rec$LONG <- ll[1L]; rec$LAT <- ll[2L]
      dist_m <- sqrt(sum((target - anchor)^2))
      rec$anchor_mv <- as.integer(dist_m > 1e-8); rec$anchor_km <- dist_m / 1000.0
      records[[length(records) + 1L]] <- rec
      support_rows[[length(support_rows) + 1L]] <- sf::st_sf(point_id = sample_id, cell_id = ident, stratum = as.integer(item$stratum), geometry = cell)
    }
  }
  if (!length(records)) stop("Environmental stratified sampling retained no cells")
  out <- sf::st_transform(do.call(rbind, records), sf::st_crs(points))
  cell_frame <- do.call(rbind, cells)

  if (!is.null(output_path)) {
    dir.create(dirname(output_path), recursive = TRUE, showWarnings = FALSE)
    sf::st_write(out, output_path, delete_dsn = TRUE, quiet = TRUE)
    cell_path <- sub("\\.[^.]+$", ".cells.gpkg", output_path)
    sf::st_write(cell_frame, cell_path, layer = "cells", delete_dsn = TRUE, quiet = TRUE)
    sf::st_write(do.call(rbind, support_rows), cell_path, layer = "sample_support", append = TRUE, quiet = TRUE)
    audit <- list(
      algorithm = "env-sampling-v1",
      sampling_method = method_name,
      mode = mode,
      allocation = allocation,
      mask_file = normalizePath(cropland_raster, winslash = "/"),
      covariate_file = normalizePath(covariate_raster, winslash = "/"),
      mask_year = mask_year,
      classes = as.list(classes),
      cell_crs = as.character(cell_crs),
      strata_requested = as.integer(strata),
      samples_per_stratum = as.integer(samples_per_stratum),
      total_samples = total_samples,
      pca_variance = as.numeric(pca_variance),
      min_stratum_frac = as.numeric(min_stratum_frac),
      seed = as.integer(seed),
      area_basis = "raster_pixel_centres_unknown_area_not_extrapolated",
      total_cropland_ha = sum(cell_frame$cell_crop),
      excluded_cropland_ha = sum(cell_frame$cell_crop[cell_frame$retained == 0L]),
      unknown_area_ha = sum(cell_frame$cell_ha * (1.0 - cell_frame$known_frac)),
      cell_env_stats = cell_env_stats
    )
    if (exists("audit_cells")) audit <- c(audit, audit_cells(cell_frame, if (clip_to_boundary) boundary else NULL))
    jsonlite::write_json(audit, sub("\\.[^.]+$", ".sampling.json", output_path), auto_unbox = TRUE, pretty = TRUE)
  }
  list(points = out, cells = cell_frame)
}

build_domain_env_stratified_grid <- function(
    boundary,
    cropland_raster,
    covariate_raster,
    classes,
    strata = 25L,
    mode = "medoid",
    samples_per_stratum = 1L,
    total_samples = NULL,
    allocation = "proportional",
    seed = 42L,
    pca_variance = 0.95,
    block_weights = NULL,
    min_stratum_frac = 0.005,
    cell_crs = "EPSG:5070",
    id_col = "ID",
    output_path = NULL,
    mask_year = 2024L,
    sample_stride = NULL) {
  if (is.null(boundary) || !nrow(boundary)) stop("Nonempty boundary sf object required")
  if (!length(classes)) stop("Nonempty cropland classes required")
  if (!mode %in% c("medoid", "stratified_random")) stop("Unknown env sampling mode: ", mode)

  domain_sf <- sf::st_sf(geometry = sf::st_union(sf::st_transform(boundary, cell_crs)))
  .validate_equal_area_crs(domain_sf, cell_crs)
  domain <- sf::st_geometry(domain_sf)
  domain_area_ha <- as.numeric(sf::st_area(domain)) / 10000.0
  method_name <- if (mode == "medoid") "domain_env_kmeans_medoid" else "domain_env_kmeans_random"

  r_crop <- terra::rast(cropland_raster)[[1L]]
  r_cov <- terra::rast(covariate_raster)
  if (!nzchar(terra::crs(r_crop)) || terra::is.lonlat(r_crop)) stop("Cropland raster requires a projected metric CRS")
  if (!nzchar(terra::crs(r_cov))) stop("Covariate raster requires a defined CRS")

  domain_r <- sf::st_transform(domain, terra::crs(r_crop))
  v <- terra::vect(domain_r)
  cropped <- terra::crop(r_crop, v, snap = "out")
  stride <- if (is.null(sample_stride)) {
    if (terra::ncell(cropped) > 4000000L) 10L else 1L
  } else {
    max(1L, as.integer(sample_stride))
  }

  inside_r <- terra::rasterize(v, terra::rast(cropped), field = 1L, background = NA, touches = FALSE)
  inside <- !is.na(terra::values(inside_r, mat = FALSE))
  vals <- terra::values(cropped, mat = FALSE)
  valid <- inside & !is.na(vals)
  crop <- valid & (vals %in% classes)
  crop_count <- sum(crop)
  if (crop_count == 0L) stop("Domain environmental sampling retained no cropland pixels")

  inside_count <- sum(inside)
  valid_count <- sum(valid)
  denominator <- max(inside_count, as.numeric(terra::expanse(v, unit = "m")) / prod(terra::res(cropped)))
  frac <- if (denominator > 0) crop_count / denominator else 0.0
  known <- if (denominator > 0) valid_count / denominator else 0.0
  total_crop_ha <- domain_area_ha * frac

  crop_cells <- which(crop)
  if (stride > 1L) {
    rc <- terra::rowColFromCell(cropped, crop_cells)
    keep <- ((rc[, 1L] - 1L) %% stride == 0L) & ((rc[, 2L] - 1L) %% stride == 0L)
    crop_cells <- crop_cells[keep]
  }
  if (!length(crop_cells)) stop("Domain environmental sampling retained no cropland pixels")
  xy <- terra::xyFromCell(cropped, crop_cells)
  crop_xy <- sf::sf_project(from = terra::crs(r_crop), to = sf::st_crs(cell_crs)$wkt, pts = xy)
  cov_pts <- sf::sf_project(from = sf::st_crs(cell_crs)$wkt, to = terra::crs(r_cov), pts = crop_xy)
  ext_df <- terra::extract(r_cov, cov_pts, method = "simple")
  if ("ID" %in% colnames(ext_df)) ext_df <- ext_df[, setdiff(colnames(ext_df), "ID"), drop = FALSE]
  features <- as.matrix(ext_df)

  sel_res <- select_env_stratified_samples(
    crop_xy, features, strata = strata, mode = mode,
    samples_per_stratum = samples_per_stratum, total_samples = total_samples,
    allocation = allocation, seed = seed, pca_variance = pca_variance,
    block_weights = block_weights, min_stratum_frac = min_stratum_frac,
    return_info = TRUE
  )
  chosen <- sel_res$selected

  records <- list(); support_rows <- list()
  for (seq_idx in seq_along(chosen)) {
    item <- chosen[[seq_idx]]
    sample_id <- sprintf("%08d", seq_idx)
    stratum_id <- as.integer(item$stratum)
    cell_id <- sprintf("%08d", stratum_id)
    target <- crop_xy[item$index, ]
    pt_sf <- sf::st_sfc(sf::st_point(as.numeric(target)), crs = cell_crs)
    ll <- sf::st_coordinates(sf::st_transform(pt_sf, 4326))[1L, ]
    w_ha <- total_crop_ha * as.numeric(item$weight)
    rec <- sf::st_sf(
      ID = sample_id,
      cell_id = cell_id,
      samp_meth = method_name,
      samp_ver = "env-sampling-v1",
      stratum = stratum_id,
      strat_n = as.integer(item$stratum_n),
      strat_wt = as.numeric(item$stratum_weight),
      sample_n = length(chosen),
      weight_ha = w_ha,
      cell_crop = total_crop_ha,
      crop_ha = w_ha,
      cell_ha = domain_area_ha,
      full_ha = domain_area_ha,
      crop_frac = frac,
      crop_pct = 100.0 * frac,
      known_frac = known,
      orig_lon = ll[1L],
      orig_lat = ll[2L],
      LONG = ll[1L],
      LAT = ll[2L],
      anchor_mv = 0L,
      anchor_km = 0.0,
      geometry = pt_sf
    )
    if (id_col != "ID") {
      names(rec)[names(rec) == "ID"] <- id_col
    }
    records[[seq_idx]] <- rec
    support_rows[[seq_idx]] <- sf::st_sf(point_id = sample_id, cell_id = cell_id, stratum = stratum_id, geometry = domain)
  }
  out <- sf::st_transform(do.call(rbind, records), sf::st_crs(boundary))
  domain_frame <- sf::st_sf(cell_id = "domain", cell_ha = domain_area_ha, cell_crop = total_crop_ha, known_frac = known, retained = 1L, geometry = domain)

  if (!is.null(output_path)) {
    dir.create(dirname(output_path), recursive = TRUE, showWarnings = FALSE)
    sf::st_write(out, output_path, delete_dsn = TRUE, quiet = TRUE)
    cell_path <- sub("\\.[^.]+$", ".cells.gpkg", output_path)
    sf::st_write(domain_frame, cell_path, layer = "domain", delete_dsn = TRUE, quiet = TRUE)
    sf::st_write(do.call(rbind, support_rows), cell_path, layer = "sample_support", append = TRUE, quiet = TRUE)
    audit <- list(
      algorithm = "env-sampling-v1-domain",
      sampling_method = method_name,
      mode = mode,
      allocation = allocation,
      mask_file = normalizePath(cropland_raster, winslash = "/"),
      covariate_file = normalizePath(covariate_raster, winslash = "/"),
      mask_year = mask_year,
      classes = as.list(classes),
      cell_crs = as.character(cell_crs),
      sample_stride = as.integer(stride),
      sampled_cropland_pixels = as.integer(nrow(crop_xy)),
      full_cropland_pixels = as.integer(crop_count),
      strata_requested = as.integer(strata),
      samples_per_stratum = as.integer(samples_per_stratum),
      total_samples = total_samples,
      pca_variance = as.numeric(pca_variance),
      min_stratum_frac = as.numeric(min_stratum_frac),
      seed = as.integer(seed),
      area_basis = "raster_pixel_centres_unknown_area_not_extrapolated",
      total_cropland_ha = total_crop_ha,
      domain_area_ha = domain_area_ha,
      known_frac = known,
      env_info = sel_res$info
    )
    jsonlite::write_json(audit, sub("\\.[^.]+$", ".sampling.json", output_path), auto_unbox = TRUE, pretty = TRUE)
  }
  list(points = out, domain = domain_frame)
}
