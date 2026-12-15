#!/usr/bin/env python3
# File: tests/test_polaris.py
# ---------------------------------------------------------------------------
# OFFLINE tests for the POLARIS soil source (Tier-0 deterministic drop-in).
# No network and no DSSAT install required: the tile-streaming fetch is isolated
# from the pure tile-addressing / unit-transform / van-Genuchten / .SOL-writer
# helpers, which are exercised here with deterministic synthetic inputs. A
# cross-language section asserts the R twin carries the same API + algorithm.
# ---------------------------------------------------------------------------

import pathlib
import math
import os
import sys
import tempfile

import numpy as np
import pandas as pd
import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
_WORKSPACE = os.path.dirname(_REPO)
sys.path.insert(0, os.path.join(_REPO, "python"))


def test_polaris_import_and_export():
    import cropmodel_data
    assert hasattr(cropmodel_data, "process_soils_polaris")


def test_tile_addressing():
    from cropmodel_data import soil_polaris as p
    assert p._polaris_tile(42.35, -93.40) == "lat4243_lon-94-93"
    assert p._polaris_tile(35.91, -101.40) == "lat3536_lon-102-101"
    assert p._polaris_tile(40.0, -100.0) == "lat4041_lon-100-99"


def test_nominal_integer_edges_have_consistent_tile_ownership():
    from cropmodel_data import soil_polaris as p
    for lat in [35., np.nextafter(35., -np.inf), np.nextafter(35., np.inf)]:
        for lon in [-96., -96.000000000000014, np.nextafter(-96., np.inf)]:
            assert p._polaris_tile(lat, lon) == "lat3536_lon-96-95"
    assert p._polaris_tile(34.99999, -96.00001) == "lat3435_lon-97-96"


def test_extraction_recovers_extent_roundoff_and_preserves_real_outside(tmp_path):
    from cropmodel_data import soil_polaris as p
    import rasterio
    from rasterio.transform import from_bounds
    path = tmp_path / "edge.tif"
    # Reproduce the east extent of the archived -96-degree failed tile.
    right = -96.0000000000094
    with rasterio.open(path, "w", driver="GTiff", width=2, height=2,
                       count=1, dtype="float32", crs="EPSG:4326", nodata=-9999,
                       transform=from_bounds(-97, 35, right, 36, 2, 2)) as dst:
        dst.write(np.array([[10, 20], [30, 40]], dtype="float32"), 1)
    with rasterio.open(path) as src:
        points = [(-96.000000000000014, 35.75), (-96.5, 35.75), (-95.9, 35.75)]
        adjusted = p._polaris_sample_points(src, points)
        sampled = list(src.sample(adjusted, masked=True))
        assert sampled[0][0] == 20
        assert adjusted[1] == points[1] and adjusted[2] == points[2]
        assert np.ma.is_masked(sampled[2][0])


def test_log_back_transform():
    from cropmodel_data import soil_polaris as p
    assert abs(p._backtransform("om", 0.0) - 1.0) < 1e-12
    assert abs(p._backtransform("alpha", -2.0) - 0.01) < 1e-12
    assert abs(p._backtransform("ksat", 1.0) - 10.0) < 1e-12
    assert p._backtransform("clay", 25.0) == 25.0
    assert math.isnan(p._backtransform("om", float("nan")))


def test_van_genuchten_water_limits_ordering():
    from cropmodel_data import soil_polaris as p
    wl = p.water_limits(theta_r=0.08, theta_s=0.46, alpha=0.02, n=1.4)
    assert wl["SLLL"] < wl["SDUL"] < wl["SSAT"]
    assert 0.10 < wl["SLLL"] < 0.25
    assert 0.30 < wl["SDUL"] < 0.50
    assert abs(wl["SSAT"] - 0.46) < 1e-9
    assert p._vg_theta(1500.0, 0.08, 0.46, 0.02, 1.4) < \
        p._vg_theta(33.0, 0.08, 0.46, 0.02, 1.4)


def test_water_limits_fallback_and_guards():
    from cropmodel_data import soil_polaris as p
    wl = p.water_limits(float("nan"), float("nan"), float("nan"), float("nan"),
                        sand=40.0, clay=20.0, om_pct=2.0)
    assert wl["SLLL"] >= 0.02
    assert wl["SDUL"] - wl["SLLL"] >= 0.04 - 1e-9
    assert wl["SSAT"] - wl["SDUL"] >= 0.04 - 1e-9
    wl2 = p.water_limits(0.03, 0.33, 0.08, 2.6, sand=95.0, clay=2.0, om_pct=0.3)
    assert wl2["SLLL"] < wl2["SDUL"] < wl2["SSAT"]


def test_ssks_clamp():
    from cropmodel_data import soil_polaris as p
    assert p._ssks_cmhr(10.0) == 10.0
    assert p._ssks_cmhr(5000.0) == 999.0
    assert p._ssks_cmhr(-1.0) == 0.0
    assert p._ssks_cmhr(float("nan")) == -99.0


def test_sol_writer_roundtrip():
    from cropmodel_data import soil_polaris as p
    prof = pd.DataFrame({
        "ID": ["00000001"] * 2,
        "latitude": [42.35, 42.35], "longitude": [-93.40, -93.40],
        "depth_bottom": [5, 15], "depth_center": [2.5, 10.0],
        "SLLL": [0.177, 0.182], "SDUL": [0.415, 0.421], "SSAT": [0.460, 0.466],
        "SSKS": [1.2, 0.9], "bd": [1.35, 1.38], "oc_pct": [2.10, 1.80],
        "clay": [26.0, 28.0], "silt": [41.0, 40.0], "ph": [6.2, 6.4],
    })
    prof = prof.iloc[[0,1,1,1,1,1]].reset_index(drop=True)
    prof["depth_bottom"] = [5,15,30,60,100,200]
    prof["depth_center"] = [2.5,10,22.5,45,80,150]
    with tempfile.TemporaryDirectory() as work:
        p._format_dssat_sol_file(prof, work, source_tag="p50")
        txt = pathlib.Path(os.path.join(work, "00000001.SOL")).read_text()
    assert "*SOILS: POLARIS v1.0" in txt
    assert "statistic=p50" in txt
    assert "@  SLB" in txt
    layer = next(ln for ln in txt.splitlines() if ln.strip().startswith("5 "))
    cols = layer.split()
    slll, sdul, ssat = float(cols[2]), float(cols[3]), float(cols[4])
    assert slll < sdul < ssat


def test_r_python_parity_markers():
    import cropmodel_data
    assert hasattr(cropmodel_data, "process_soils_polaris")
    assert callable(cropmodel_data.process_soils_polaris)

    rel = "R/soil_polaris.R"
    candidates = [
        os.path.join(_REPO, rel),
        os.path.join(_REPO, "R", "cropmodeldata", rel),
        os.path.join(_WORKSPACE, "cropmodel_data", rel),
    ]
    target = next((c for c in candidates if os.path.isfile(c)), None)
    if target is None:
        pytest.skip(f"Sibling R source file not found: {rel}")

    src = pathlib.Path(target).read_text(encoding="utf-8", errors="replace")
    for marker in ("process_soils_polaris", "POLARIS", "hydrology.cee.duke.edu",
                   "theta_r", "p50", "saxton_rawls", "ID = FALSE",
                   "POLARIS_TIMEOUT_SEC", "POLARIS_RETRIES"):
        assert marker in src, f"{rel} missing expected marker {marker!r}"


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
