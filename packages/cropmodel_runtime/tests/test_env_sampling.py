import json
import os
from pathlib import Path
import subprocess

import numpy as np
import pytest
import geopandas as gpd
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from cropmodel_data import find_rscript
from cropmodel_runtime.env_sampling import (
    build_domain_env_stratified_grid,
    build_env_stratified_grid,
    select_env_stratified_samples,
    stratified_mean_and_se,
)


def _env_sampling_rscript(tmp_path):
    def unavailable(reason):
        if os.environ.get("CROPMODEL_REQUIRE_R_PARITY") == "1":
            pytest.fail(reason)
        pytest.skip(reason)

    rscript = find_rscript()
    if not rscript:
        unavailable("R env sampling parity requires Rscript")
    probe = tmp_path / "env-sampling-req.R"
    probe.write_text(
        """packages <- c("sf", "terra", "jsonlite")
missing <- packages[!vapply(packages, requireNamespace, logical(1), quietly=TRUE)]
if (length(missing)) {
  cat("R env sampling dependencies unavailable:", paste(missing, collapse=", "))
  quit(status=42L)
}
""",
        encoding="utf-8",
    )
    res = subprocess.run([rscript, "--vanilla", str(probe)], capture_output=True, text=True, timeout=60)
    if res.returncode == 42:
        unavailable(res.stdout.strip())
    assert res.returncode == 0, "R dependency probe failed: " + res.stdout + res.stderr
    return rscript


@pytest.fixture
def env_landscape(tmp_path):
    # 10x10 landscape: cropland (class 82) in rows 0..3 and 6..9, plus mixed patches.
    crop_mask = np.zeros((10, 10), dtype="uint8")
    crop_mask[:, 0:3] = 82
    crop_mask[6:, 7:] = 82
    crop_mask[0, 0] = 255  # unknown pixel

    crop_tif = tmp_path / "mask.tif"
    tf = from_origin(0, 1000, 100, 100)
    with rasterio.open(
        crop_tif,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="uint8",
        crs="EPSG:5070",
        transform=tf,
        nodata=255,
    ) as dst:
        dst.write(crop_mask, 1)

    # 3 covariate bands with 3 distinct regimes across the cropland pixels.
    cov = np.zeros((3, 10, 10), dtype="float32")
    # Regime A: top-left (rows 0..4, cols 0..3)
    cov[0, 0:5, :] = 2500.0
    cov[1, 0:5, :] = 120.0
    cov[2, 0:5, :] = 10.0
    # Regime B: bottom-left (rows 5..9, cols 0..3)
    cov[0, 5:10, 0:5] = 4000.0
    cov[1, 5:10, 0:5] = 220.0
    cov[2, 5:10, 0:5] = 35.0
    # Regime C: bottom-right (rows 5..9, cols 5..9)
    cov[0, 5:10, 5:10] = 3200.0
    cov[1, 5:10, 5:10] = 50.0
    cov[2, 5:10, 5:10] = 5.0
    # Leave one pixel NaN to test spatial nearest-neighbor fallback assignment.
    cov[:, 1, 0] = np.nan

    cov_tif = tmp_path / "cov.tif"
    with rasterio.open(
        cov_tif,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=3,
        dtype="float32",
        crs="EPSG:5070",
        transform=tf,
        nodata=-9999.0,
    ) as dst:
        dst.write(cov)

    points = gpd.GeoDataFrame({"ID": ["00000001"]}, geometry=[Point(500, 500)], crs=5070)
    boundary = gpd.GeoDataFrame(geometry=[box(0, 0, 1000, 1000)], crs=5070)
    return crop_tif, cov_tif, points, boundary


def test_env_stratified_separates_bimodal_regimes_in_interleaved_space():
    # Spatial coordinates interleaved (checkerboard), while features fall into 2 clean regimes.
    xy = np.array([[x * 100.0, y * 100.0] for x in range(10) for y in range(10)])
    regime = np.array([(x + y) % 2 for x in range(10) for y in range(10)], dtype=float)
    rng = np.random.default_rng(7)
    features = np.column_stack(
        [
            1000.0 + 2000.0 * regime + rng.normal(0, 10.0, size=100),
            50.0 + 150.0 * regime + rng.normal(0, 2.0, size=100),
            10.0 + 25.0 * regime + rng.normal(0, 0.5, size=100),
        ]
    )
    chosen, info = select_env_stratified_samples(xy, features, strata=2, mode="medoid", return_info=True)
    assert info["k_actual"] == 2
    assert len(chosen) == 2
    picked_regimes = {int(round(regime[item["index"]])) for item in chosen}
    assert picked_regimes == {0, 1}
    assert sum(item["weight"] for item in chosen) == pytest.approx(1.0)


def test_env_sampling_is_input_order_independent_and_reproducible():
    rng = np.random.default_rng(123)
    xy = rng.uniform(0, 10000, size=(120, 2))
    feats = np.column_stack([xy[:, 0] * 0.1 + rng.normal(0, 5, 120), xy[:, 1] * 0.2, rng.normal(0, 1, 120)])
    for mode in ("medoid", "stratified_random"):
        a = select_env_stratified_samples(xy, feats, strata=3, mode=mode, samples_per_stratum=2, seed=99)
        b = select_env_stratified_samples(xy[::-1], feats[::-1], strata=3, mode=mode, samples_per_stratum=2, seed=99)
        assert [(tuple(xy[item["index"]]), pytest.approx(item["weight"])) for item in a] == [
            (tuple(xy[::-1][item["index"]]), pytest.approx(item["weight"])) for item in b
        ]


def test_allocation_neyman_vs_proportional_and_se():
    rng = np.random.default_rng(11)
    # 2 strata: Stratum 1 has 80 pts with tiny spread; Stratum 2 has 40 pts with huge spread.
    xy = np.vstack([rng.uniform(0, 100, size=(80, 2)), rng.uniform(500, 600, size=(40, 2))])
    feats = np.vstack(
        [
            np.column_stack([np.full(80, 10.0) + rng.normal(0, 0.05, 80), np.zeros(80)]),
            np.column_stack([np.full(40, 50.0) + rng.normal(0, 8.0, 40), rng.normal(0, 4.0, 40)]),
        ]
    )
    prop = select_env_stratified_samples(
        xy, feats, strata=2, mode="stratified_random", total_samples=12, allocation="proportional", seed=5
    )
    neym = select_env_stratified_samples(
        xy, feats, strata=2, mode="stratified_random", total_samples=12, allocation="neyman", seed=5
    )
    prop_n_s2 = sum(1 for r in prop if r["stratum"] == 2)
    neym_n_s2 = sum(1 for r in neym if r["stratum"] == 2)
    assert neym_n_s2 > prop_n_s2
    assert sum(r["weight"] for r in neym) == pytest.approx(1.0)

    # Check stratified_mean_and_se against manual formula.
    est = stratified_mean_and_se(
        values=[10.0, 12.0, 20.0, 26.0],
        stratum_ids=[1, 1, 2, 2],
        stratum_weights=[0.75, 0.75, 0.25, 0.25],
    )
    assert est["mean"] == pytest.approx(0.75 * 11.0 + 0.25 * 23.0)
    expected_se = np.sqrt((0.75 ** 2) * (2.0 / 2) + (0.25 ** 2) * (18.0 / 2))
    assert est["se"] == pytest.approx(expected_se)


def test_small_cluster_merge_and_uniform_features():
    xy = np.array([[float(i), 0.0] for i in range(50)])
    # 48 points around 0, 2 outliers far away (4% < 5% min_stratum_frac) -> merged into 1 stratum
    feats = np.zeros((50, 2))
    feats[:48, 0] = np.linspace(0, 1, 48)
    feats[48:, 0] = 100.0
    chosen, info = select_env_stratified_samples(
        xy, feats, strata=2, mode="medoid", min_stratum_frac=0.05, return_info=True
    )
    assert info["k_actual"] == 1
    assert len(chosen) == 1

    uniform = np.ones((50, 2))
    chosen_u, info_u = select_env_stratified_samples(xy, uniform, strata=3, mode="medoid", return_info=True)
    assert info_u["k_actual"] == 1
    assert chosen_u[0]["weight"] == pytest.approx(1.0)


def test_build_env_stratified_grid_conserves_area_and_sidecars(env_landscape, tmp_path):
    crop_tif, cov_tif, points, boundary = env_landscape
    for mode, sps in (("medoid", 1), ("stratified_random", 2)):
        out_path = tmp_path / f"{mode}.shp"
        out, cells = build_env_stratified_grid(
            points,
            crop_tif,
            cov_tif,
            1000.0,
            [82],
            strata=3,
            mode=mode,
            samples_per_stratum=sps,
            boundary=boundary,
            output_path=out_path,
        )
        assert out.crop_ha.sum() == pytest.approx(41.0)
        assert cells.cell_crop.sum() == pytest.approx(41.0)
        assert cells.known_frac.iloc[0] == pytest.approx(0.99)
        assert out.ID.str.len().eq(8).all() and out.ID.is_unique
        assert out.cell_id.eq("00000001").all()
        assert out_path.with_suffix(".cells.gpkg").exists()
        assert out_path.with_suffix(".sampling.json").exists()
        with rasterio.open(crop_tif) as src:
            assert all(v[0] == 82 for v in src.sample([(p.x, p.y) for p in out.geometry]))


def test_build_domain_env_stratified_grid_high_strata_and_area(env_landscape, tmp_path):
    crop_tif, cov_tif, _, boundary = env_landscape
    out_path = tmp_path / "domain_medoid.shp"
    out, domain_df = build_domain_env_stratified_grid(
        boundary,
        crop_tif,
        cov_tif,
        [82],
        strata=3,
        mode="medoid",
        output_path=out_path,
    )
    assert out.crop_ha.sum() == pytest.approx(41.0)
    assert domain_df.cell_crop.iloc[0] == pytest.approx(41.0)
    assert out.ID.str.len().eq(8).all() and out.ID.is_unique
    assert out_path.with_suffix(".cells.gpkg").exists()
    assert out_path.with_suffix(".sampling.json").exists()

    # Verify strata=52 works directly in select_env_stratified_samples.
    rng = np.random.default_rng(1)
    xy = rng.uniform(0, 10000, size=(300, 2))
    feats = np.column_stack([xy[:, 0], xy[:, 1], rng.normal(0, 1, 300)])
    chosen, info = select_env_stratified_samples(
        xy, feats, strata=52, mode="medoid", min_stratum_frac=0.0, return_info=True
    )
    assert info["k_actual"] == 52
    assert len(chosen) == 52
    assert sum(item["weight"] for item in chosen) == pytest.approx(1.0)


def test_native_r_env_sampling_core_parity(tmp_path):
    rscript = _env_sampling_rscript(tmp_path)
    # Two separated Gaussian clusters (with deterministic tight medoids).
    rng = np.random.default_rng(7)
    xy = np.vstack([
        np.column_stack([rng.normal(1000, 100, 40), rng.normal(1000, 100, 40)]),
        np.column_stack([rng.normal(5000, 100, 60), rng.normal(5000, 100, 60)]),
    ])
    # Exact cluster centers as rows 0 and 40 to make medoid unique.
    xy[0] = [1000.0, 1000.0]
    xy[40] = [5000.0, 5000.0]
    feats = np.vstack([
        np.column_stack([np.full(40, 10.0), np.full(40, 100.0), np.full(40, 5.0)]),
        np.column_stack([np.full(60, 50.0), np.full(60, 300.0), np.full(60, 25.0)]),
    ])
    np.savetxt(tmp_path / "xy.csv", xy, delimiter=",")
    np.savetxt(tmp_path / "feats.csv", feats, delimiter=",")

    py_chosen, py_info = select_env_stratified_samples(xy, feats, strata=2, mode="medoid", return_info=True)
    py_est = stratified_mean_and_se([10.0, 12.0, 20.0, 26.0], [1, 1, 2, 2], [0.75, 0.75, 0.25, 0.25])

    src_r = Path(__file__).resolve().parents[1] / "R" / "cropmodelruntime" / "R" / "env_sampling.R"
    script = tmp_path / "core_parity.R"
    script.write_text(
        """args <- commandArgs(TRUE)
source(args[1])
xy <- as.matrix(read.csv(file.path(args[2], "xy.csv"), header = FALSE))
feats <- as.matrix(read.csv(file.path(args[2], "feats.csv"), header = FALSE))
res <- select_env_stratified_samples(xy, feats, strata = 2L, mode = "medoid", return_info = TRUE)
est <- stratified_mean_and_se(c(10, 12, 20, 26), c(1, 1, 2, 2), c(0.75, 0.75, 0.25, 0.25))
out <- list(
  k_actual = res$info$k_actual,
  n_pcs = res$info$n_pcs,
  evr = res$info$explained_variance_ratio,
  weights = vapply(res$selected, function(s) s$weight, numeric(1)),
  coords = unname(lapply(res$selected, function(s) as.numeric(xy[s$index, ]))),
  est_mean = est$mean,
  est_se = est$se
)
jsonlite::write_json(out, file.path(args[2], "r_core.json"), auto_unbox = TRUE, digits = 12)
""",
        encoding="utf-8",
    )
    proc = subprocess.run([rscript, "--vanilla", str(script), str(src_r), str(tmp_path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    r_out = json.loads((tmp_path / "r_core.json").read_text(encoding="utf-8"))

    assert r_out["k_actual"] == py_info["k_actual"] == 2
    assert r_out["n_pcs"] == py_info["n_pcs"]
    np.testing.assert_allclose(r_out["evr"], py_info["explained_variance_ratio"], atol=1e-6)
    np.testing.assert_allclose(r_out["weights"], [c["weight"] for c in py_chosen], atol=1e-9)
    np.testing.assert_allclose(r_out["coords"], [xy[c["index"]] for c in py_chosen], atol=1e-7)
    assert r_out["est_mean"] == pytest.approx(py_est["mean"], abs=1e-9)
    assert r_out["est_se"] == pytest.approx(py_est["se"], abs=1e-9)


def test_native_r_build_env_stratified_grid_parity(env_landscape, tmp_path):
    rscript = _env_sampling_rscript(tmp_path)
    crop_tif, cov_tif, points, boundary = env_landscape
    points.to_file(tmp_path / "points.gpkg")
    boundary.to_file(tmp_path / "boundary.gpkg")

    py_cell, _ = build_env_stratified_grid(
        points, crop_tif, cov_tif, 1000.0, [82], strata=3, mode="medoid", boundary=boundary
    )
    py_dom, _ = build_domain_env_stratified_grid(
        boundary, crop_tif, cov_tif, [82], strata=3, mode="medoid"
    )

    src_dir = Path(__file__).resolve().parents[1] / "R" / "cropmodelruntime" / "R"
    script = tmp_path / "grid_parity.R"
    script.write_text(
        """args <- commandArgs(TRUE)
source(file.path(args[1], "cell_geometry.R"))
source(file.path(args[1], "env_sampling.R"))
library(sf)
pts <- st_read(file.path(args[2], "points.gpkg"), quiet = TRUE)
bnd <- st_read(file.path(args[2], "boundary.gpkg"), quiet = TRUE)
cell_res <- build_env_stratified_grid(
  pts, file.path(args[2], "mask.tif"), file.path(args[2], "cov.tif"),
  1000, c(82), strata = 3L, mode = "medoid", boundary = bnd,
  output_path = file.path(args[2], "r_cell.shp")
)$points
dom_res <- build_domain_env_stratified_grid(
  bnd, file.path(args[2], "mask.tif"), file.path(args[2], "cov.tif"),
  c(82), strata = 3L, mode = "medoid",
  output_path = file.path(args[2], "r_dom.shp")
)$points
write.csv(cbind(st_drop_geometry(cell_res), st_coordinates(cell_res)), file.path(args[2], "r_cell.csv"), row.names = FALSE)
write.csv(cbind(st_drop_geometry(dom_res), st_coordinates(dom_res)), file.path(args[2], "r_dom.csv"), row.names = FALSE)
""",
        encoding="utf-8",
    )
    proc = subprocess.run([rscript, "--vanilla", str(script), str(src_dir), str(tmp_path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr

    import pandas as pd

    for py_df, r_csv in ((py_cell, "r_cell.csv"), (py_dom, "r_dom.csv")):
        r_df = pd.read_csv(tmp_path / r_csv, dtype={"ID": str, "cell_id": str})
        assert list(py_df["ID"]) == list(r_df["ID"])
        assert float(r_df["crop_ha"].sum()) == pytest.approx(41.0, abs=1e-6)
        assert float(r_df["crop_ha"].sum()) == pytest.approx(float(py_df["crop_ha"].sum()), abs=1e-6)
        np.testing.assert_allclose(sorted(py_df["strat_wt"]), sorted(r_df["strat_wt"]), atol=1e-6)
        np.testing.assert_allclose(py_df[["LONG", "LAT"]], r_df[["LONG", "LAT"]], atol=1e-5)

