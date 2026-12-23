"""The Python landcover aggregation gives the cells terra::aggregate(na.rm = TRUE) gives in R."""
import importlib.util
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

SCRIPT = Path(__file__).resolve().parents[1] / "python_scripts" / "landcover_raster_to_gridpoints.py"


def test_missing_pixels_and_edge_blocks_are_kept(tmp_path):
    spec = importlib.util.spec_from_file_location("landcover_raster_to_gridpoints", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    values = np.ones((5, 5), dtype=np.uint8)
    values[0, 0] = 255                    # one missing pixel must not blank its block
    values[0, 1] = 0
    values[2:4, 2:4] = 255                # a fully missing block is dropped
    values[4, 4] = 0
    raster = tmp_path / "crop.tif"
    with rasterio.open(raster, "w", driver="GTiff", height=5, width=5, count=1, dtype="uint8",
                       crs="EPSG:5070", transform=from_origin(0, 5000, 1000, 1000), nodata=255) as dst:
        dst.write(values, 1)

    everything = tmp_path / "all.shp"
    module.raster_to_cropland_points(str(raster), str(tmp_path), str(everything),
                                     str(tmp_path / "filtered.shp"), grid_resolution_m=2000)
    points = gpd.read_file(everything)
    assert len(points) == 8               # 3 x 3 blocks, one of them entirely missing
    column = next(c for c in points if points[c].dtype.kind == "f" and np.isclose(points[c], 2 / 3).any())
    projected = points.to_crs("EPSG:5070")
    cells = {(round(p.x), round(p.y)): v for p, v in zip(projected.geometry, points[column])}
    assert cells[(1000, 4000)] == pytest.approx(2 / 3)      # mean of the three valid pixels
    assert cells[(5000, 0)] == 0                            # corner block of a single pixel
    assert cells[(5000, 4000)] == 1
