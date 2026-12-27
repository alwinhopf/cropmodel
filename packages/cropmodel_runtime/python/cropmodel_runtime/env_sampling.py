"""Environmental stratified sampling using PCA + feature-space k-means.

Partitions cropland pixels within each parent grid cell (or domain) along
biophysical gradients (climate, soil, terrain) and selects either deterministic
stratum medoids or probability-sampled points with unbiased variance estimators.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

# scipy (cKDTree) and scikit-learn (KMeans) are imported inside
# select_env_stratified_samples so `import cropmodel_runtime` stays light.


def _affine_apply(tf, x, y):
    """Apply an affine transform to coordinates (``@`` on affine>=2.4, else ``*``)."""
    try:
        return tf @ (x, y)
    except TypeError:
        return tf * (x, y)


def _shapely_reproject(func, geom):
    """Reproject a shapely geometry with ``func(x, y) -> (x, y)`` (shapely 2 API)."""
    import shapely

    def apply(coords):
        xs, ys = func(coords[:, 0], coords[:, 1])
        return np.column_stack([np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)])
    return shapely.transform(geom, apply)


def _canonical_pca(z_fit: np.ndarray, pca_variance: float, max_pcs: int = 6):
    """Fit SVD PCA on standardized features with deterministic sign convention."""
    mean_z = z_fit.mean(axis=0)
    centered = z_fit - mean_z
    _, singular, vt = np.linalg.svd(centered, full_matrices=False)
    total_var = float((singular ** 2).sum())
    if total_var <= 0:
        return mean_z, vt[:1], np.array([1.0]), 1
    evr = (singular ** 2) / total_var
    for idx in range(vt.shape[0]):
        row = vt[idx]
        max_pos = int(np.argmax(np.abs(row)))
        if row[max_pos] < 0:
            vt[idx] = -row
    cum = np.cumsum(evr)
    n_pcs = int(np.searchsorted(cum, pca_variance - 1e-12) + 1)
    n_pcs = max(1, min(n_pcs, vt.shape[0], int(max_pcs)))
    return mean_z, vt[:n_pcs], evr[:n_pcs], n_pcs


def _allocate_samples(
    counts: list[int],
    spreads: list[float],
    total_samples: int,
    allocation: str,
) -> list[int]:
    """Allocate integer sample counts per stratum using proportional or Neyman rules."""
    h_count = len(counts)
    total_pop = sum(counts)
    target = min(int(total_samples), total_pop)
    if target < h_count:
        raise ValueError(
            f"total_samples ({total_samples}) must be at least the number of strata ({h_count})"
        )
    min_each = [min(2, c) for c in counts]
    if sum(min_each) > target:
        min_each = [1] * h_count

    if allocation == "proportional":
        scores = np.asarray(counts, dtype=float)
    elif allocation == "neyman":
        scores = np.array(
            [c * max(float(s), 1e-6) for c, s in zip(counts, spreads)],
            dtype=float,
        )
    else:
        raise ValueError(f"Unknown allocation method: {allocation}")

    if scores.sum() <= 0:
        scores = np.ones(h_count, dtype=float)

    n_alloc = list(min_each)
    remaining = target - sum(n_alloc)
    if remaining <= 0:
        return n_alloc

    # Iterative water-filling + largest-remainder allocation respecting stratum caps.
    while remaining > 0:
        capacities = [counts[i] - n_alloc[i] for i in range(h_count)]
        active = [i for i, cap in enumerate(capacities) if cap > 0]
        if not active:
            break
        active_scores = scores[active]
        if active_scores.sum() <= 0:
            active_scores = np.ones(len(active), dtype=float)
        raw = remaining * active_scores / active_scores.sum()
        floored = np.floor(raw).astype(int)
        added = 0
        for pos, idx in enumerate(active):
            take = min(int(floored[pos]), capacities[idx])
            n_alloc[idx] += take
            added += take
        remaining -= added
        if remaining == 0:
            break
        remainders = [(raw[pos] - floored[pos], -idx, idx) for pos, idx in enumerate(active)]
        remainders.sort(reverse=True)
        progressed = False
        for _, _, idx in remainders:
            if remaining == 0:
                break
            if n_alloc[idx] < counts[idx]:
                n_alloc[idx] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return n_alloc


def select_env_stratified_samples(
    xy,
    features,
    *,
    strata: int = 3,
    mode: str = "medoid",
    samples_per_stratum: int = 1,
    total_samples: int | None = None,
    allocation: str = "proportional",
    seed: int = 42,
    pca_variance: float = 0.95,
    block_weights=None,
    min_stratum_frac: float = 0.05,
    fit_max_pixels: int = 50000,
    return_info: bool = False,
):
    """Stratify cropland pixels via PCA + feature-space k-means and select samples.

    Parameters
    ----------
    xy : array-like, shape (N, 2)
        Cropland pixel coordinates in metric equal-area CRS.
    features : array-like, shape (N, P)
        Environmental covariates aligned to ``xy``.
    strata : int
        Target number of environmental strata (1..256, same bound as the R twin).
    mode : {"medoid", "stratified_random"}
        ``medoid`` selects the pixel closest to each stratum centroid in PC space.
        ``stratified_random`` draws ``n_h`` points without replacement per stratum.
    samples_per_stratum : int
        Samples per stratum when ``mode="stratified_random"`` and ``total_samples`` is None.
    total_samples : int, optional
        Total sample budget across all strata for ``mode="stratified_random"``.
    allocation : {"proportional", "neyman"}
        Budget allocation across strata when ``total_samples`` is specified.
    seed : int
        Random seed for k-means initialization and within-stratum random draws.
    pca_variance : float
        Cumulative variance fraction (0, 1] used to select principal components.
    block_weights : sequence of float, optional
        Non-negative feature weights of length P applied after z-scoring.
    min_stratum_frac : float
        Minimum pixel share per stratum; smaller clusters are merged into the
        nearest remaining cluster centroid in PC space.
    """
    xy = np.asarray(xy, dtype=float).reshape(-1, 2)
    feats = np.asarray(features, dtype=float)
    if feats.ndim == 1:
        feats = feats.reshape(-1, 1)
    n_pts = len(xy)
    if not n_pts or not np.isfinite(xy).all():
        raise ValueError("Finite nonempty cropland coordinates required")
    if feats.shape[0] != n_pts or feats.shape[1] < 1:
        raise ValueError("features must have shape (N, P) matching xy")
    if int(strata) != strata or not 1 <= strata <= 256:
        raise ValueError("strata must be an integer in 1..256")
    if mode not in ("medoid", "stratified_random"):
        raise ValueError(f"Unknown mode: {mode}")
    if allocation not in ("proportional", "neyman"):
        raise ValueError(f"Unknown allocation: {allocation}")
    if not 0 < float(pca_variance) <= 1.0:
        raise ValueError("pca_variance must be in (0, 1]")
    if not 0 <= float(min_stratum_frac) < 1.0:
        raise ValueError("min_stratum_frac must be in [0, 1)")
    if int(samples_per_stratum) < 1:
        raise ValueError("samples_per_stratum must be >= 1")

    if block_weights is not None:
        bw = np.asarray(block_weights, dtype=float)
        if bw.shape != (feats.shape[1],) or np.any(bw < 0) or not np.isfinite(bw).all() or bw.sum() <= 0:
            raise ValueError("block_weights must be non-negative finite weights of length P with positive sum")
    else:
        bw = None

    from scipy.spatial import cKDTree
    from sklearn.cluster import KMeans

    # Sort canonically by (x, y) for strict input-order invariance.
    canon_order = np.lexsort((xy[:, 1], xy[:, 0]))
    xy_c = xy[canon_order]
    feats_c = feats[canon_order]

    finite_mask = np.isfinite(feats_c).all(axis=1)
    if not finite_mask.any():
        raise ValueError("All covariate feature rows contain non-finite values")
    env_valid_frac = float(finite_mask.mean())
    finite_idx = np.flatnonzero(finite_mask)
    feats_fin = feats_c[finite_idx]

    # Fit standardization/PCA/k-means on a deterministic strided subsample if huge.
    if len(finite_idx) > int(fit_max_pixels):
        fit_pos = np.linspace(0, len(finite_idx) - 1, int(fit_max_pixels), dtype=int)
    else:
        fit_pos = np.arange(len(finite_idx), dtype=int)
    feats_fit = feats_fin[fit_pos]

    col_mean = feats_fit.mean(axis=0)
    col_std = feats_fit.std(axis=0)
    active = col_std > 1e-12
    if bw is not None:
        active = active & (bw > 0)

    if not active.any():
        # Environmentally uniform cell: single stratum covering all cropland.
        pc_fin = np.zeros((len(finite_idx), 1), dtype=float)
        labels_c = np.zeros(n_pts, dtype=int)
        n_pcs = 1
        evr = np.array([1.0])
    else:
        z_fin = (feats_fin[:, active] - col_mean[active]) / col_std[active]
        if bw is not None:
            z_fin = z_fin * np.sqrt(bw[active])
        z_fit = z_fin[fit_pos]
        mean_z, vt_k, evr, n_pcs = _canonical_pca(z_fit, float(pca_variance))
        pc_fin = (z_fin - mean_z) @ vt_k.T
        pc_fit = pc_fin[fit_pos]

        unique_fit = np.unique(np.round(pc_fit, 9), axis=0)
        k_target = min(int(strata), len(unique_fit))
        if k_target <= 1:
            labels_fin = np.zeros(len(finite_idx), dtype=int)
        else:
            km = KMeans(n_clusters=k_target, n_init=10, random_state=int(seed))
            km.fit(pc_fit)
            centers = km.cluster_centers_
            d2 = ((pc_fin[:, None, :] - centers[None, :, :]) ** 2).sum(axis=2)
            labels_fin = np.argmin(d2, axis=1)

            # Merge any cluster below min_stratum_frac into nearest remaining centroid.
            while True:
                uniq, counts_arr = np.unique(labels_fin, return_counts=True)
                if len(uniq) <= 1:
                    break
                fracs = counts_arr / float(len(labels_fin))
                min_pos = int(np.argmin(fracs))
                if fracs[min_pos] >= float(min_stratum_frac):
                    break
                small_lbl = uniq[min_pos]
                other_lbls = [lbl for lbl in uniq if lbl != small_lbl]
                small_center = pc_fin[labels_fin == small_lbl].mean(axis=0)
                other_centers = np.array([pc_fin[labels_fin == lbl].mean(axis=0) for lbl in other_lbls])
                dists = ((other_centers - small_center) ** 2).sum(axis=1)
                target_lbl = other_lbls[int(np.argmin(dists))]
                labels_fin[labels_fin == small_lbl] = target_lbl

        if finite_mask.all():
            labels_c = labels_fin
        else:
            tree = cKDTree(xy_c[finite_idx])
            nonfin_idx = np.flatnonzero(~finite_mask)
            _, nn = tree.query(xy_c[nonfin_idx])
            labels_c = np.empty(n_pts, dtype=int)
            labels_c[finite_idx] = labels_fin
            labels_c[nonfin_idx] = labels_fin[nn]

    # Order strata deterministically along PC centroids.
    raw_labels = sorted(np.unique(labels_c))
    centroids = {}
    fin_lookup = {int(cidx): pos for pos, cidx in enumerate(finite_idx)}
    for lbl in raw_labels:
        members = np.flatnonzero(labels_c == lbl)
        fin_members = [fin_lookup[int(m)] for m in members if int(m) in fin_lookup]
        if fin_members:
            centroids[lbl] = pc_fin[fin_members].mean(axis=0)
        else:
            centroids[lbl] = np.zeros(n_pcs, dtype=float)

    ordered_raw = sorted(raw_labels, key=lambda lbl: tuple(round(float(v), 12) for v in centroids[lbl]))

    stratum_groups = []
    stratum_spreads = []
    for new_id, lbl in enumerate(ordered_raw, 1):
        members = np.flatnonzero(labels_c == lbl)
        fin_pos_list = [fin_lookup[int(m)] for m in members if int(m) in fin_lookup]
        if fin_pos_list:
            c_vec = centroids[lbl]
            d2_fin = ((pc_fin[fin_pos_list] - c_vec) ** 2).sum(axis=1)
            spread = float(np.sqrt(np.mean(d2_fin)))
        else:
            spread = 0.0
        stratum_groups.append((new_id, members, fin_pos_list, centroids[lbl]))
        stratum_spreads.append(spread)

    if mode == "stratified_random":
        pop_counts = [len(g[1]) for g in stratum_groups]
        if total_samples is not None:
            nh_list = _allocate_samples(pop_counts, stratum_spreads, int(total_samples), allocation)
        else:
            nh_list = [min(c, int(samples_per_stratum)) for c in pop_counts]
    else:
        nh_list = [1] * len(stratum_groups)

    selected = []
    for (stratum_id, members, fin_pos_list, c_vec), n_h in zip(stratum_groups, nh_list):
        stratum_weight = float(len(members)) / float(n_pts)
        if mode == "medoid":
            if fin_pos_list:
                fin_canon_indices = np.array([int(finite_idx[p]) for p in fin_pos_list], dtype=int)
                d2 = ((pc_fin[fin_pos_list] - c_vec) ** 2).sum(axis=1)
                min_d2 = d2.min()
                ties = fin_canon_indices[np.isclose(d2, min_d2, rtol=0.0, atol=1e-12)]
                # Already sorted canonically by (x, y), so index 0 breaks ties deterministically.
                chosen_c = int(ties[0])
                pc_dist = float(np.sqrt(min_d2))
            else:
                centre_xy = xy_c[members].mean(axis=0)
                d2_xy = ((xy_c[members] - centre_xy) ** 2).sum(axis=1)
                chosen_c = int(members[int(np.argmin(d2_xy))])
                pc_dist = 0.0
            selected.append(
                {
                    "index": int(canon_order[chosen_c]),
                    "weight": stratum_weight,
                    "stratum": int(stratum_id),
                    "stratum_n": 1,
                    "stratum_weight": stratum_weight,
                    "pc_dist": pc_dist,
                }
            )
        else:
            rng = np.random.default_rng(int(seed) + int(stratum_id))
            picked_pos = rng.choice(len(members), size=int(n_h), replace=False)
            picked_pos.sort()
            w_each = stratum_weight / float(n_h)
            for pos in picked_pos:
                chosen_c = int(members[int(pos)])
                if chosen_c in fin_lookup:
                    pc_dist = float(np.linalg.norm(pc_fin[fin_lookup[chosen_c]] - c_vec))
                else:
                    pc_dist = float("nan")
                selected.append(
                    {
                        "index": int(canon_order[chosen_c]),
                        "weight": w_each,
                        "stratum": int(stratum_id),
                        "stratum_n": int(n_h),
                        "stratum_weight": stratum_weight,
                        "pc_dist": pc_dist,
                    }
                )

    info = {
        "k_requested": int(strata),
        "k_actual": len(stratum_groups),
        "n_pcs": int(n_pcs),
        "explained_variance_ratio": [float(v) for v in evr],
        "env_valid_frac": env_valid_frac,
        "stratum_weights": {int(g[0]): float(len(g[1])) / float(n_pts) for g in stratum_groups},
        "stratum_counts": {int(g[0]): int(len(g[1])) for g in stratum_groups},
    }
    return (selected, info) if return_info else selected


def stratified_mean_and_se(values, stratum_ids, stratum_weights):
    """Compute design-based stratified mean and standard error.

    Parameters
    ----------
    values : array-like
        Observed or simulated outcome per sample point.
    stratum_ids : array-like
        Stratum identifier per sample point.
    stratum_weights : array-like or dict
        Stratum area share W_h (summing to 1). If array-like, aligned with
        ``values`` (constant within each stratum); if dict, keyed by stratum_id.
    """
    vals = np.asarray(values, dtype=float)
    sids = np.asarray(stratum_ids)
    if len(vals) != len(sids) or not len(vals):
        raise ValueError("Nonempty aligned values and stratum_ids required")

    if isinstance(stratum_weights, dict):
        w_map = {k: float(v) for k, v in stratum_weights.items()}
    else:
        sw = np.asarray(stratum_weights, dtype=float)
        if len(sw) != len(vals):
            raise ValueError("stratum_weights length must match values")
        w_map = {}
        for sid, w in zip(sids, sw):
            if sid in w_map and not np.isclose(w_map[sid], float(w), rtol=1e-6, atol=1e-9):
                raise ValueError(f"Inconsistent stratum weight for stratum {sid}")
            w_map[sid] = float(w)

    unique_strata = list(dict.fromkeys(sids))
    w_sum = sum(w_map[s] for s in unique_strata)
    if w_sum <= 0:
        raise ValueError("Total stratum weight must be positive")

    mean_est = 0.0
    var_est = 0.0
    se_valid = True
    per_stratum = {}
    for sid in unique_strata:
        mask = sids == sid
        y_h = vals[mask]
        y_h = y_h[np.isfinite(y_h)]
        n_h = len(y_h)
        if n_h == 0:
            raise ValueError(f"Stratum {sid} has no finite observations")
        w_h = w_map[sid] / w_sum
        y_bar = float(y_h.mean())
        mean_est += w_h * y_bar
        if n_h >= 2:
            s2_h = float(y_h.var(ddof=1))
            var_est += (w_h ** 2) * (s2_h / float(n_h))
        else:
            s2_h = float("nan")
            se_valid = False
        per_stratum[sid] = {"n_h": n_h, "weight": w_h, "mean": y_bar, "sd": float(np.sqrt(s2_h)) if np.isfinite(s2_h) else float("nan")}

    se_est = float(np.sqrt(var_est)) if se_valid else float("nan")
    return {"mean": float(mean_est), "se": se_est, "strata": per_stratum}


def _extract_covariates_for_points(cov_src, crop_xy_metric: np.ndarray, to_cov_transform) -> np.ndarray:
    """Fast windowed extraction of all covariate bands for metric coordinates."""
    from rasterio.windows import Window, from_bounds

    cx, cy = to_cov_transform(crop_xy_metric[:, 0], crop_xy_metric[:, 1])
    cx = np.asarray(cx, dtype=float)
    cy = np.asarray(cy, dtype=float)
    minx, maxx = float(np.nanmin(cx)), float(np.nanmax(cx))
    miny, maxy = float(np.nanmin(cy)), float(np.nanmax(cy))

    win = from_bounds(minx, miny, maxx, maxy, transform=cov_src.transform).round_offsets()
    win = Window(
        int(win.col_off) - 2,
        int(win.row_off) - 2,
        int(np.ceil(win.width)) + 5,
        int(np.ceil(win.height)) + 5,
    )
    try:
        win = win.intersection(Window(0, 0, cov_src.width, cov_src.height))
    except Exception:
        return np.full((len(crop_xy_metric), cov_src.count), np.nan, dtype=float)

    data = cov_src.read(window=win, masked=True)
    arr = np.where(np.ma.getmaskarray(data), np.nan, data.data.astype(float))
    win_tf = cov_src.window_transform(win)
    cols_f, rows_f = _affine_apply(~win_tf, cx, cy)
    rows = np.floor(rows_f).astype(int)
    cols = np.floor(cols_f).astype(int)
    inside = (rows >= 0) & (rows < arr.shape[1]) & (cols >= 0) & (cols < arr.shape[2])

    out = np.full((len(crop_xy_metric), arr.shape[0]), np.nan, dtype=float)
    if inside.any():
        out[inside] = arr[:, rows[inside], cols[inside]].T
    return out


def build_env_stratified_grid(
    points,
    cropland_raster,
    covariate_raster,
    grid_spacing_m: float,
    classes,
    *,
    strata: int = 3,
    mode: str = "medoid",
    samples_per_stratum: int = 1,
    total_samples: int | None = None,
    allocation: str = "proportional",
    seed: int = 42,
    pca_variance: float = 0.95,
    block_weights=None,
    min_stratum_frac: float = 0.05,
    min_fraction: float = 0.0,
    boundary=None,
    clip_to_boundary: bool = True,
    cell_crs: str = "EPSG:5070",
    id_col: str = "ID",
    output_path=None,
    mask_year: int | None = 2024,
):
    """Generate an area-conserving environmental stratified sampling grid.

    Mirrors ``cropmodel_runtime.sampling.build_sampling_grid`` geometry,
    equal-area CRS validation, pixel-centre cropland support, and sidecars.
    """
    import geopandas as gpd
    import rasterio
    from pyproj import CRS, Transformer
    from rasterio.features import geometry_mask
    from rasterio.mask import mask
    from shapely.geometry import Point, box, mapping

    if not 0 <= min_fraction <= 1 or grid_spacing_m <= 0 or not classes:
        raise ValueError("Invalid cell size, fraction or cropland classes")
    if mode not in ("medoid", "stratified_random"):
        raise ValueError(f"Unknown env sampling mode: {mode}")

    crs = CRS.from_user_input(cell_crs)
    if "BND_MODE" in points and points.BND_MODE.eq("cell_intersection").any():
        if (
            not points.BND_MODE.eq("cell_intersection").all()
            or "GRID_CRS" not in points
            or any(CRS.from_user_input(value) != crs for value in points.GRID_CRS.unique())
        ):
            raise ValueError("Intersection grid cell CRS must match sampling_cell_crs")
    if not crs.is_projected or any(abs(a.unit_conversion_factor - 1) > 1e-9 for a in crs.axis_info):
        raise ValueError("sampling_cell_crs must be a metric equal-area projection")
    method = (crs.coordinate_operation.method_name if crs.coordinate_operation else "").lower()
    if not any(word in method for word in ("equal area", "equal-area", "equal earth", "mollweide", "sinusoidal")):
        raise ValueError("sampling_cell_crs must be an equal-area projection")

    metric = points.to_crs(crs)
    domain = None
    if clip_to_boundary:
        if boundary is None or boundary.empty:
            raise ValueError("Boundary required when clip_to_boundary is true")
        domain = boundary.to_crs(crs).geometry.union_all()

    method_name = "env_kmeans_medoid" if mode == "medoid" else "env_kmeans_random"
    id_stride = max(int(strata) * int(samples_per_stratum), int(total_samples or 0), 1)

    records, cells, support_rows, cell_env_stats = [], [], [], []
    with rasterio.open(cropland_raster) as crop_src, rasterio.open(covariate_raster) as cov_src:
        if crop_src.crs is None or not crop_src.crs.is_projected:
            raise ValueError("Cropland raster requires a projected metric CRS")
        if cov_src.crs is None:
            raise ValueError("Covariate raster requires a defined CRS")
        to_raster = Transformer.from_crs(crs, crop_src.crs, always_xy=True).transform
        to_metric = Transformer.from_crs(crop_src.crs, crs, always_xy=True).transform
        to_cov = Transformer.from_crs(crs, cov_src.crs, always_xy=True).transform
        to_wgs = Transformer.from_crs(crs, 4326, always_xy=True).transform
        half = float(grid_spacing_m) / 2.0

        for _, row in metric.sort_values(id_col).iterrows():
            ident = str(row[id_col])
            anchor = row.geometry
            cell = box(anchor.x - half, anchor.y - half, anchor.x + half, anchor.y + half)
            if domain is not None:
                cell = cell.intersection(domain)
            if cell.is_empty:
                continue
            area_ha = cell.area / 10000.0
            raster_cell = _shapely_reproject(to_raster, cell)
            crop_xy = np.empty((0, 2), dtype=float)
            frac = 0.0
            known = 0.0
            try:
                arr, affine = mask(crop_src, [mapping(raster_cell)], crop=True, filled=False)
            except ValueError:
                arr = None
            if arr is not None:
                data = arr[0]
                inside = geometry_mask([mapping(raster_cell)], data.shape, affine, invert=True)
                valid = inside & ~np.ma.getmaskarray(data)
                crop = valid & np.isin(data.data, classes)
                pixel_area = abs(affine.a * affine.e - affine.b * affine.d)
                denominator = max(float(inside.sum()), raster_cell.area / pixel_area)
                if denominator:
                    frac = float(crop.sum() / denominator)
                    known = float(valid.sum() / denominator)
                rr, cc = np.where(crop)
                if len(rr):
                    xx, yy = rasterio.transform.xy(affine, rr, cc, offset="center")
                    xx, yy = to_metric(xx, yy)
                    crop_xy = np.column_stack([xx, yy])

            crop_ha = area_ha * frac
            eligible = len(crop_xy) > 0 and frac > 0 and frac >= min_fraction
            cells.append(
                dict(
                    cell_id=ident,
                    cell_ha=area_ha,
                    cell_crop=crop_ha,
                    known_frac=known,
                    retained=int(eligible),
                    geometry=cell,
                )
            )
            if not eligible:
                continue

            features = _extract_covariates_for_points(cov_src, crop_xy, to_cov)
            chosen, info = select_env_stratified_samples(
                crop_xy,
                features,
                strata=strata,
                mode=mode,
                samples_per_stratum=samples_per_stratum,
                total_samples=total_samples,
                allocation=allocation,
                seed=seed,
                pca_variance=pca_variance,
                block_weights=block_weights,
                min_stratum_frac=min_stratum_frac,
                return_info=True,
            )
            cell_env_stats.append(dict(cell_id=ident, **info))
            lon0, lat0 = to_wgs(anchor.x, anchor.y)

            if not ident.isdigit() or int(ident) * id_stride + len(chosen) > 99999999:
                raise ValueError("Stratified DSSAT IDs exceed eight digits or cell ID is nonnumeric")

            for seq_idx, item in enumerate(chosen, 1):
                sample_id = f"{int(ident) * id_stride + seq_idx:08d}"
                target = Point(*crop_xy[item["index"]])
                lon, lat = to_wgs(target.x, target.y)
                rec = row.drop(labels=[metric.geometry.name]).to_dict()
                rec.update(
                    {
                        id_col: sample_id,
                        "cell_id": ident,
                        "samp_meth": method_name,
                        "samp_ver": "env-sampling-v1",
                        "stratum": int(item["stratum"]),
                        "strat_n": int(item["stratum_n"]),
                        "strat_wt": float(item["stratum_weight"]),
                        "sample_n": len(chosen),
                        "weight_ha": crop_ha * float(item["weight"]),
                        "cell_crop": crop_ha,
                        "crop_ha": crop_ha * float(item["weight"]),
                        "cell_ha": area_ha,
                        "full_ha": float(grid_spacing_m) ** 2 / 10000.0,
                        "crop_frac": frac,
                        "crop_pct": 100.0 * frac,
                        "known_frac": known,
                        "orig_lon": lon0,
                        "orig_lat": lat0,
                        "LONG": lon,
                        "LAT": lat,
                        "anchor_mv": int(target.distance(anchor) > 1e-8),
                        "anchor_km": target.distance(anchor) / 1000.0,
                        "geometry": target,
                    }
                )
                records.append(rec)
                support_rows.append(dict(point_id=sample_id, cell_id=ident, stratum=int(item["stratum"]), geometry=cell))

    if not records:
        raise ValueError("Environmental stratified sampling retained no cells")

    out = gpd.GeoDataFrame(records, crs=crs).to_crs(points.crs)
    cell_frame = gpd.GeoDataFrame(cells, crs=crs)

    if output_path:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out.to_file(output_path, index=False)
        cell_path = output_path.with_suffix(".cells.gpkg")
        cell_frame.to_file(cell_path, layer="cells", driver="GPKG", index=False)
        gpd.GeoDataFrame(support_rows, crs=crs).to_file(cell_path, layer="sample_support", driver="GPKG", index=False)

        audit = dict(
            algorithm="env-sampling-v1",
            sampling_method=method_name,
            mode=mode,
            allocation=allocation,
            mask_file=str(Path(cropland_raster).resolve()),
            covariate_file=str(Path(covariate_raster).resolve()),
            mask_year=mask_year,
            classes=list(classes),
            cell_crs=str(cell_crs),
            strata_requested=int(strata),
            samples_per_stratum=int(samples_per_stratum),
            total_samples=total_samples,
            pca_variance=float(pca_variance),
            min_stratum_frac=float(min_stratum_frac),
            seed=int(seed),
            area_basis="raster_pixel_centres_unknown_area_not_extrapolated",
            total_cropland_ha=float(cell_frame.cell_crop.sum()),
            excluded_cropland_ha=float(cell_frame.loc[cell_frame.retained == 0, "cell_crop"].sum()),
            unknown_area_ha=float((cell_frame.cell_ha * (1.0 - cell_frame.known_frac)).sum()),
            cell_env_stats=cell_env_stats,
        )
        from .cell_geometry import audit_cells

        audit.update(audit_cells(cell_frame, boundary if clip_to_boundary else None))
        output_path.with_suffix(".sampling.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")

    return out, cell_frame


def build_domain_env_stratified_grid(
    boundary,
    cropland_raster,
    covariate_raster,
    classes,
    *,
    strata: int = 25,
    mode: str = "medoid",
    samples_per_stratum: int = 1,
    total_samples: int | None = None,
    allocation: str = "proportional",
    seed: int = 42,
    pca_variance: float = 0.95,
    block_weights=None,
    min_stratum_frac: float = 0.005,
    cell_crs: str = "EPSG:5070",
    id_col: str = "ID",
    output_path=None,
    mask_year: int | None = 2024,
    sample_stride: int | None = None,
):
    """Stratify an entire study domain via PCA + feature-space k-means.

    Unlike ``build_env_stratified_grid`` (which stratifies within fixed square
    cells), this treats all eligible cropland inside ``boundary`` as the
    sampling frame, partitions it into ``strata`` growing-environment strata,
    and places either 1 medoid or ``n_h`` random points per stratum.
    """
    import geopandas as gpd
    import rasterio
    from pyproj import CRS, Transformer
    from rasterio.features import geometry_mask
    from rasterio.windows import Window, from_bounds
    from shapely.geometry import Point, box, mapping
    from shapely.prepared import prep

    if boundary is None or boundary.empty:
        raise ValueError("Nonempty boundary GeoDataFrame required")
    if not classes:
        raise ValueError("Nonempty cropland classes required")
    if mode not in ("medoid", "stratified_random"):
        raise ValueError(f"Unknown env sampling mode: {mode}")

    crs = CRS.from_user_input(cell_crs)
    if not crs.is_projected or any(abs(a.unit_conversion_factor - 1) > 1e-9 for a in crs.axis_info):
        raise ValueError("cell_crs must be a metric equal-area projection")
    method = (crs.coordinate_operation.method_name if crs.coordinate_operation else "").lower()
    if not any(word in method for word in ("equal area", "equal-area", "equal earth", "mollweide", "sinusoidal")):
        raise ValueError("cell_crs must be an equal-area projection")

    domain = boundary.to_crs(crs).geometry.union_all()
    if domain.is_empty:
        raise ValueError("Study boundary geometry is empty")
    domain_area_ha = float(domain.area / 10000.0)
    method_name = "domain_env_kmeans_medoid" if mode == "medoid" else "domain_env_kmeans_random"

    with rasterio.open(cropland_raster) as crop_src, rasterio.open(covariate_raster) as cov_src:
        if crop_src.crs is None or not crop_src.crs.is_projected:
            raise ValueError("Cropland raster requires a projected metric CRS")
        if cov_src.crs is None:
            raise ValueError("Covariate raster requires a defined CRS")
        to_raster = Transformer.from_crs(crs, crop_src.crs, always_xy=True).transform
        to_metric = Transformer.from_crs(crop_src.crs, crs, always_xy=True).transform
        to_cov = Transformer.from_crs(crs, cov_src.crs, always_xy=True).transform
        to_wgs = Transformer.from_crs(crs, 4326, always_xy=True).transform

        domain_r = _shapely_reproject(to_raster, domain)
        prep_domain_r = prep(domain_r)
        minx, miny, maxx, maxy = domain_r.bounds
        win_full = from_bounds(minx, miny, maxx, maxy, transform=crop_src.transform).round_offsets()
        win_full = Window(
            int(win_full.col_off) - 1,
            int(win_full.row_off) - 1,
            int(np.ceil(win_full.width)) + 2,
            int(np.ceil(win_full.height)) + 2,
        )
        try:
            win_full = win_full.intersection(Window(0, 0, crop_src.width, crop_src.height))
        except Exception as exc:
            raise ValueError("Boundary does not overlap cropland raster") from exc

        if sample_stride is None:
            total_pix = int(win_full.width) * int(win_full.height)
            stride = 10 if total_pix > 4_000_000 else 1
        else:
            stride = max(1, int(sample_stride))

        block_size = 2048
        inside_count = 0
        valid_count = 0
        crop_count = 0
        xy_chunks = []

        r0, c0 = int(win_full.row_off), int(win_full.col_off)
        r1, c1 = r0 + int(win_full.height), c0 + int(win_full.width)

        for row_off in range(r0, r1, block_size):
            h = min(block_size, r1 - row_off)
            for col_off in range(c0, c1, block_size):
                w = min(block_size, c1 - col_off)
                win = Window(col_off, row_off, w, h)
                win_tf = crop_src.window_transform(win)
                # Written out: affine 2 has no `@` for points and affine 3 deprecates `*`.
                left, top = win_tf.c, win_tf.f
                right = win_tf.a * w + win_tf.b * h + win_tf.c
                bottom = win_tf.d * w + win_tf.e * h + win_tf.f
                win_box = box(min(left, right), min(bottom, top), max(left, right), max(bottom, top))
                if not prep_domain_r.intersects(win_box):
                    continue

                data = crop_src.read(1, window=win, masked=True)
                if np.ma.getmaskarray(data).all():
                    continue
                if prep_domain_r.contains(win_box):
                    inside = np.ones(data.shape, dtype=bool)
                else:
                    inside = geometry_mask([mapping(domain_r)], data.shape, win_tf, invert=True)
                if not inside.any():
                    continue

                valid = inside & ~np.ma.getmaskarray(data)
                crop = valid & np.isin(data.data, classes)
                inside_count += int(inside.sum())
                valid_count += int(valid.sum())
                crop_count += int(crop.sum())

                if not crop.any():
                    continue
                if stride > 1:
                    row_keep = ((np.arange(h) + row_off) % stride) == 0
                    col_keep = ((np.arange(w) + col_off) % stride) == 0
                    sub_crop = crop & row_keep[:, None] & col_keep[None, :]
                else:
                    sub_crop = crop
                rr, cc = np.where(sub_crop)
                if len(rr):
                    xx, yy = rasterio.transform.xy(win_tf, rr, cc, offset="center")
                    xx, yy = to_metric(xx, yy)
                    xy_chunks.append(np.column_stack([xx, yy]))

        if not xy_chunks or crop_count == 0:
            raise ValueError("Domain environmental sampling retained no cropland pixels")

        crop_xy = np.vstack(xy_chunks)
        pixel_area = abs(crop_src.transform.a * crop_src.transform.e - crop_src.transform.b * crop_src.transform.d)
        denominator = max(float(inside_count), float(domain_r.area / pixel_area))
        frac = float(crop_count / denominator) if denominator else 0.0
        known = float(valid_count / denominator) if denominator else 0.0
        total_crop_ha = domain_area_ha * frac

        features = _extract_covariates_for_points(cov_src, crop_xy, to_cov)

    chosen, info = select_env_stratified_samples(
        crop_xy,
        features,
        strata=strata,
        mode=mode,
        samples_per_stratum=samples_per_stratum,
        total_samples=total_samples,
        allocation=allocation,
        seed=seed,
        pca_variance=pca_variance,
        block_weights=block_weights,
        min_stratum_frac=min_stratum_frac,
        return_info=True,
    )

    records = []
    support_rows = []
    for seq_idx, item in enumerate(chosen, 1):
        sample_id = f"{seq_idx:08d}"
        stratum_id = int(item["stratum"])
        cell_id = f"{stratum_id:08d}"
        target = Point(*crop_xy[item["index"]])
        lon, lat = to_wgs(target.x, target.y)
        w_ha = total_crop_ha * float(item["weight"])
        records.append(
            {
                id_col: sample_id,
                "cell_id": cell_id,
                "samp_meth": method_name,
                "samp_ver": "env-sampling-v1",
                "stratum": stratum_id,
                "strat_n": int(item["stratum_n"]),
                "strat_wt": float(item["stratum_weight"]),
                "sample_n": len(chosen),
                "weight_ha": w_ha,
                "cell_crop": total_crop_ha,
                "crop_ha": w_ha,
                "cell_ha": domain_area_ha,
                "full_ha": domain_area_ha,
                "crop_frac": frac,
                "crop_pct": 100.0 * frac,
                "known_frac": known,
                "orig_lon": lon,
                "orig_lat": lat,
                "LONG": lon,
                "LAT": lat,
                "anchor_mv": 0,
                "anchor_km": 0.0,
                "geometry": target,
            }
        )
        support_rows.append(dict(point_id=sample_id, cell_id=cell_id, stratum=stratum_id, geometry=domain))

    out = gpd.GeoDataFrame(records, crs=crs).to_crs(boundary.crs)
    domain_frame = gpd.GeoDataFrame(
        [
            dict(
                cell_id="domain",
                cell_ha=domain_area_ha,
                cell_crop=total_crop_ha,
                known_frac=known,
                retained=1,
                geometry=domain,
            )
        ],
        crs=crs,
    )

    if output_path:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out.to_file(output_path, index=False)
        cell_path = output_path.with_suffix(".cells.gpkg")
        domain_frame.to_file(cell_path, layer="domain", driver="GPKG", index=False)
        gpd.GeoDataFrame(support_rows, crs=crs).to_file(cell_path, layer="sample_support", driver="GPKG", index=False)
        audit = dict(
            algorithm="env-sampling-v1-domain",
            sampling_method=method_name,
            mode=mode,
            allocation=allocation,
            mask_file=str(Path(cropland_raster).resolve()),
            covariate_file=str(Path(covariate_raster).resolve()),
            mask_year=mask_year,
            classes=list(classes),
            cell_crs=str(cell_crs),
            sample_stride=int(stride),
            sampled_cropland_pixels=int(len(crop_xy)),
            full_cropland_pixels=int(crop_count),
            strata_requested=int(strata),
            samples_per_stratum=int(samples_per_stratum),
            total_samples=total_samples,
            pca_variance=float(pca_variance),
            min_stratum_frac=float(min_stratum_frac),
            seed=int(seed),
            area_basis="raster_pixel_centres_unknown_area_not_extrapolated",
            total_cropland_ha=float(total_crop_ha),
            domain_area_ha=float(domain_area_ha),
            known_frac=float(known),
            env_info=info,
        )
        output_path.with_suffix(".sampling.json").write_text(json.dumps(audit, indent=2) + "\n", encoding="utf-8")

    return out, domain_frame

