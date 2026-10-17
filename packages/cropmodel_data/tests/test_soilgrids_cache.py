"""Real tiny TIFFs and a mocked HTTP transport exercise cache recovery."""
import json
import warnings
from pathlib import Path
import xml.etree.ElementTree as ET

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from cropmodel_data import soilgrids_cache as cache
from cropmodel_data import soil_soilgrids_online as sg


@pytest.fixture
def remote(tmp_path, monkeypatch):
    root = tmp_path / "remote"
    root.mkdir()
    for n, x in enumerate((0, 2)):
        with rasterio.open(root / f"tile{n}.tif", "w", driver="GTiff", width=2,
                           height=2, count=1, dtype="int16", crs="EPSG:4326",
                           transform=from_origin(x, 2, 1, 1), nodata=-32768) as ds:
            ds.write(np.full((2, 2), 100 + n, dtype="int16"), 1)
    vrt = ET.Element("VRTDataset", rasterXSize="4", rasterYSize="2")
    ET.SubElement(vrt, "SRS").text = rasterio.crs.CRS.from_epsg(4326).to_wkt()
    ET.SubElement(vrt, "GeoTransform").text = "0,1,0,2,0,-1"
    band = ET.SubElement(vrt, "VRTRasterBand", dataType="Int16", band="1")
    ET.SubElement(band, "NoDataValue").text = "-32768"
    ET.SubElement(band, "Histograms")  # Present in the real cfvo indexes.
    for n in range(2):
        source = ET.SubElement(band, "ComplexSource")
        ET.SubElement(source, "SourceFilename", relativeToVRT="1").text = f"tile{n}.tif"
        ET.SubElement(source, "SourceBand").text = "1"
        ET.SubElement(source, "SourceProperties", RasterXSize="2", RasterYSize="2", DataType="Int16")
        ET.SubElement(source, "SrcRect", xOff="0", yOff="0", xSize="2", ySize="2")
        ET.SubElement(source, "DstRect", xOff=str(n * 2), yOff="0", xSize="2", ySize="2")
        ET.SubElement(source, "NODATA").text = "-32768"
    (root / "index.vrt").write_bytes(ET.tostring(vrt))
    calls = []
    failures = set()

    def get(url, destination, *args):
        calls.append(url)
        if url in failures:
            raise OSError("HTTP 503 simulated")
        src = root / ("index.vrt" if url.endswith(".vrt") else url.rsplit("/", 1)[-1])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(src.read_bytes())
        return {"url": url}
    monkeypatch.setattr(cache, "_get", get)
    return root, calls, failures


def run(path, **kwargs):
    return cache.download_soilgrids_cache(path, properties=["clay"], depths=["0-5cm"], **kwargs)


def test_index_bounds_without_deprecated_affine_operations(remote):
    index = remote[0] / "index.vrt"
    tree = ET.parse(index)
    tree.getroot().find("GeoTransform").text = "-100,0.25,0,50,0,-0.5"
    tree.write(index)
    with warnings.catch_warnings():
        warnings.simplefilter("error", PendingDeprecationWarning)
        _, _, _, sources = cache._index(index)
    assert [source[2] for source in sources] == [
        (-100, 49, -99.5, 50), (-99.5, 49, -99, 50)]


def test_region_expand_world_and_reuse_offline(remote, tmp_path):
    directory = tmp_path / "cache"
    first = run(directory, bbox=[0.1, 0.1, 1.9, 1.9])
    assert first["downloaded"] == 1 and first["selected"] == 1
    second = run(directory)
    assert second["downloaded"] == second["reused"] == 1
    remote[1].clear()
    third = run(directory)
    assert third["reused"] == 2 and not remote[1]
    path = str(directory / "clay/clay_0-5cm_mean.vrt")
    np.testing.assert_equal(sg._read_soilgrids_vrt_layer(path, [0.5, 2.5], [1.5, 1.5]), [100, 101])


def test_failed_tile_resumes_and_corruption_repaired(remote, tmp_path):
    directory = tmp_path / "cache"
    url = cache.ROOT + "clay/tile1.tif"
    remote[2].add(url)
    first = run(directory)
    assert first["downloaded"] == 1 and len(first["failed"]) == 1
    remote[2].clear()
    assert run(directory)["reused"] == 1
    (directory / "clay/tile0.tif").write_bytes(b"corrupt")
    result = run(directory)
    assert result["downloaded"] == result["reused"] == 1


def test_dry_run_limit_and_missing_local_tile(remote, tmp_path, monkeypatch):
    directory = tmp_path / "cache"
    assert run(directory, dry_run=True)["deferred"] == 2
    assert run(directory, max_tiles=1)["deferred"] == 1
    monkeypatch.setattr(sg, "_PROPS", ["clay"])
    monkeypatch.setattr(sg, "_DEPTHS", ["0-5cm"])
    points = gpd.GeoDataFrame({"ID": ["A"]}, geometry=gpd.points_from_xy([2.5], [1.5]), crs=4326)
    with pytest.raises(RuntimeError, match="Offline SoilGrids cache"):
        sg._fetch_soilgrids_vrt(points, "ID", cache_dir=directory)
    assert run(directory)["downloaded"] == 1
    assert sg._fetch_soilgrids_vrt(points, "ID", cache_dir=directory).value.tolist() == [101]


def test_invalid_tile_never_published_and_index_pinned(remote, tmp_path):
    (remote[0] / "tile0.tif").write_bytes(b"HTTP error masquerading as TIFF")
    directory = tmp_path / "cache"
    assert len(run(directory)["failed"]) == 1
    assert not (directory / "clay/tile0.tif").exists()
    with pytest.raises(ValueError, match="another source"):
        run(directory, source_root="https://example.org/")
    (directory / "indexes/clay/clay_0-5cm_mean.vrt").write_text("tampered")
    with pytest.raises(ValueError, match="checksum"):
        run(directory)


def test_reject_path_traversal(remote, tmp_path):
    index = remote[0] / "index.vrt"
    index.write_text(index.read_text().replace("tile0.tif", "../../tile0.tif"))
    with pytest.raises(ValueError, match="Unsafe"):
        run(tmp_path / "cache")


def test_outage_stops_early_and_releases_lock(remote, tmp_path):
    remote[2].add(cache.ROOT + "clay/tile0.tif")
    directory = tmp_path / "cache"
    result = run(directory, max_failures=1)
    assert result["aborted"] and result["selected"] == 1
    remote[2].clear()
    assert run(directory)["downloaded"] == 2


def test_http_retry_and_truncated_response(tmp_path, monkeypatch):
    class Response:
        status_code = 200
        headers = {"Content-Length": "4"}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def raise_for_status(self): pass
        def iter_content(self, size): yield b"12"
    calls = []
    monkeypatch.setattr(cache.requests, "get", lambda *a, **k: (calls.append(a) or Response()))
    monkeypatch.setattr(cache.time, "sleep", lambda _: None)
    with pytest.raises(OSError, match="Incomplete"):
        cache._get("https://example.org/tile", tmp_path / "tile", 2, 0)
    assert len(calls) == 2 and not (tmp_path / "tile").exists()


def test_grid_stage_prepares_region_world_and_offline(monkeypatch, tmp_path):
    points = gpd.GeoDataFrame({"ID": ["A"]}, geometry=gpd.points_from_xy([-90], [32]), crs=4326)
    calls = []
    def download(directory, bbox):
        calls.append((directory, bbox))
        return dict(downloaded=0, reused=36, failed=[], deferred=0)
    monkeypatch.setattr(cache, "download_soilgrids_cache", download)
    cache.prepare_soilgrids_cache(points, str(tmp_path), download=True)
    assert calls[-1][1] == pytest.approx([-90.02, 31.98, -89.98, 32.02])
    cache.prepare_soilgrids_cache(points, str(tmp_path), download=True, scope="world")
    assert calls[-1][1] is None
    cache.prepare_soilgrids_cache(points, str(tmp_path), download=True, bbox=[-91,31,-89,33])
    assert calls[-1][1] == [-91,31,-89,33]
    cache.prepare_soilgrids_cache(points, str(tmp_path), download=False)
    cache.prepare_soilgrids_cache(points, "", download=True)
    assert len(calls) == 3
    monkeypatch.setattr(cache, "download_soilgrids_cache", lambda *a, **k: dict(failed=["503"], deferred=0))
    with pytest.raises(RuntimeError, match="incomplete"):
        cache.prepare_soilgrids_cache(points, str(tmp_path), download=True)
