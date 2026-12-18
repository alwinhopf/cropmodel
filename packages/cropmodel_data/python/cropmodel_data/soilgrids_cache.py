"""Resumable, snapshot-pinned SoilGrids tile mirror and offline VRT indexes.

No raster resampling or scientific conversion takes place here. Failed tiles
restart individually; validated tiles are retained across regions and runs.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import time
from urllib.parse import urljoin
import xml.etree.ElementTree as ET

import requests
import rasterio
from rasterio.crs import CRS
from rasterio.transform import Affine
from rasterio.warp import transform_bounds

from .input_lock import acquire_input_lock, release_input_lock

ROOT = "https://files.isric.org/soilgrids/latest/data/"
PROPERTIES = ("clay", "sand", "silt", "soc", "bdod", "cfvo")
DEPTHS = ("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")


def prepare_soilgrids_cache(gridfile, cache_dir, download=False, scope="region",
                           bbox=None, buffer_degrees=0.02):
    """Prepare the cache once before a gridded soil stage; no-op if disabled.

    Regional bounds default to the full grid plus a small configurable buffer
    for geographic fallback. Acquisition errors remain retryable task failures.
    """
    if not cache_dir:
        return None
    if scope not in ("region", "world"):
        raise ValueError("soilgrids_cache_scope must be region or world")
    if not math.isfinite(buffer_degrees) or buffer_degrees < 0:
        raise ValueError("soilgrids_cache_buffer_degrees must be finite and nonnegative")
    if not download:
        return None
    if scope == "world":
        bounds = None
    elif bbox is not None and len(bbox):
        bounds = list(bbox)
    else:
        bounds = gridfile.to_crs("EPSG:4326").total_bounds.tolist()
        pad = max(buffer_degrees, 1e-6)
        bounds = [max(-180, bounds[0] - pad), max(-90, bounds[1] - pad),
                  min(180, bounds[2] + pad), min(90, bounds[3] + pad)]
    print(f"[SoilGrids cache] preparing {scope}: {cache_dir}; bbox={bounds}", flush=True)
    result = download_soilgrids_cache(cache_dir, bbox=bounds)
    if result["failed"] or result["deferred"] or result.get("aborted"):
        raise RuntimeError(f"SoilGrids cache acquisition incomplete; rerun to resume. Details: {result}")
    return result


def _atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def _json(path, value):
    _atomic(path, json.dumps(value, indent=2, allow_nan=False).encode())


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _get(url, destination, attempts, retry_delay):
    """Only publish complete HTTP responses; keep the old cache on failure."""
    part = destination.with_name(destination.name + ".part")
    destination.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(attempts):
        try:
            with requests.get(url, stream=True, timeout=(15, 60),
                              headers={"Accept-Encoding": "identity"}) as response:
                response.raise_for_status()
                if response.status_code != 200:
                    raise IOError(f"Expected complete HTTP 200 response: {url}")
                with part.open("wb") as stream:
                    for block in response.iter_content(1024 * 1024):
                        stream.write(block)
                size = response.headers.get("Content-Length")
                if size is not None and part.stat().st_size != int(size):
                    raise IOError(f"Incomplete HTTP body: {url}")
                metadata = {"url": url, "etag": response.headers.get("ETag"),
                            "last_modified": response.headers.get("Last-Modified")}
            os.replace(part, destination)
            return metadata
        except (requests.RequestException, OSError):
            if attempt + 1 == attempts:
                raise
            time.sleep(min(60, retry_delay * 2 ** attempt))


def _index(path):
    root = ET.parse(path).getroot()
    if root.tag != "VRTDataset" or len(root.findall("VRTRasterBand")) != 1:
        raise ValueError("Expected a single-band SoilGrids VRT")
    crs = CRS.from_wkt(root.findtext("SRS"))
    transform = Affine.from_gdal(*map(float, root.findtext("GeoTransform").split(",")))
    if transform.b != 0 or transform.d != 0 or transform.a <= 0 or transform.e >= 0:
        raise ValueError("Expected north-up SoilGrids grid")
    band = root.find("VRTRasterBand")
    if band.findtext("NoDataValue") is None:
        raise ValueError("SoilGrids index must declare nodata")
    sources = []
    for source in band:
        if source.tag not in ("ComplexSource", "SimpleSource"):
            if source.tag not in ("Metadata", "NoDataValue", "ColorInterp", "Description", "Histograms"):
                raise ValueError(f"Unsupported VRT element: {source.tag}")
            continue
        filename = source.find("SourceFilename")
        name = PurePosixPath(filename.text)
        if (filename.get("relativeToVRT") != "1" or name.is_absolute()
                or ".." in name.parts or ":" in str(name) or "\\" in str(name)
                or name.suffix.lower() != ".tif"):
            raise ValueError("Unsafe or non-relative VRT source filename")
        filename.text = name.as_posix()
        rect = source.find("DstRect").attrib
        x, y, w, h = (float(rect[k]) for k in ("xOff", "yOff", "xSize", "ySize"))
        # The north-up check above guarantees zero rotation/shear. Evaluate
        # coordinates directly: compatible with Affine 2 and 3 without the
        # deprecated * operator or a new minimum dependency for @.
        left, top = transform.c + transform.a * x, transform.f + transform.e * y
        right = transform.c + transform.a * (x + w)
        bottom = transform.f + transform.e * (y + h)
        sources.append((name, source, (left, bottom, right, top)))
    if not sources:
        raise ValueError("No GeoTIFF sources in SoilGrids index")
    # Drop global statistics/overviews: they are unnecessary and may reference
    # remote resources. Only whitelisted metadata and validated sources survive.
    clean = ET.Element("VRTDataset", root.attrib)
    for tag in ("SRS", "GeoTransform"):
        clean.append(root.find(tag))
    clean_band = ET.SubElement(clean, "VRTRasterBand", band.attrib)
    ET.SubElement(clean_band, "NoDataValue").text = band.findtext("NoDataValue")
    for _, source, _ in sources:
        clean_band.append(source)
    return clean, crs, transform, sources


def _validate(path, source, crs, transform, bounds):
    with rasterio.open(path) as raster:
        props = source.find("SourceProperties").attrib
        if (raster.count != 1 or raster.width != int(props["RasterXSize"])
                or raster.height != int(props["RasterYSize"]) or raster.crs != crs
                or raster.dtypes[0] != "int16" or raster.nodata != -32768):
            raise ValueError(f"Unexpected SoilGrids tile metadata: {path}")
        expected = (bounds[0], transform.a, 0, bounds[3], 0, transform.e)
        if any(abs(a - b) > 1e-5 for a, b in zip(raster.transform.to_gdal(), expected)):
            raise ValueError(f"Tile does not match VRT placement: {path}")
        for _, window in raster.block_windows(1):
            raster.read(1, window=window)  # Decode every block, not only the header.


def download_soilgrids_cache(cache_dir, bbox=None, properties=None, depths=None,
                            source_root=ROOT, attempts=3, retry_delay=5,
                            max_tiles=None, dry_run=False, max_failures=5):
    """Mirror mean tiles for WGS84 west,south,east,north bounds, or the world.

    Returns counts and failures. A dry run fetches/pins indexes only. max_tiles
    limits new downloads (not cache hits), allowing incremental global fills.
    The root is pinned to one source; use a new directory for a new release.
    """
    properties = [properties] if isinstance(properties, str) else list(properties or PROPERTIES)
    depths = [depths] if isinstance(depths, str) else list(depths or DEPTHS)
    if not set(properties) <= set(PROPERTIES) or not set(depths) <= set(DEPTHS):
        raise ValueError("Unsupported SoilGrids property or depth")
    if attempts < 1 or retry_delay < 0 or max_failures < 1 or (max_tiles is not None and max_tiles < 1):
        raise ValueError("Invalid retry or tile limit")
    if bbox is not None:
        bbox = list(map(float, bbox))
        if (len(bbox) != 4 or not all(map(math.isfinite, bbox)) or
                not -180 <= bbox[0] < bbox[2] <= 180 or not -90 <= bbox[1] < bbox[3] <= 90):
            raise ValueError("bbox must be west,south,east,north; split antimeridian regions")
    if not source_root.startswith(("https://", "http://")):
        raise ValueError("source_root must be an HTTP(S) URL")
    source_root = source_root.rstrip("/") + "/"
    cache = Path(cache_dir).resolve()
    handle = acquire_input_lock(cache, timeout_seconds=5)
    summary = dict(selected=0, downloaded=0, reused=0, deferred=0, failed=[],
                   aborted=False, dry_run=bool(dry_run))
    consecutive_failures = 0
    try:
        identity = cache / "cache.json"
        if identity.exists():
            if json.loads(identity.read_text(encoding="utf-8"))["source_root"] != source_root:
                raise ValueError("Cache belongs to another source; use a new directory")
        else:
            _json(identity, {"schema": 1, "source_root": source_root,
                             "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
        for prop in dict.fromkeys(properties):
            for depth in dict.fromkeys(depths):
                layer = f"{prop}_{depth}_mean"
                index = cache / "indexes" / prop / f"{layer}.vrt"
                index_url = urljoin(source_root, f"{prop}/{layer}.vrt")
                if not index.exists():
                    candidate = index.with_suffix(".download")
                    meta = _get(index_url, candidate, attempts, retry_delay)
                    _index(candidate)
                    meta["sha256"] = _sha(candidate)
                    _json(index.with_suffix(".json"), meta)
                    os.replace(candidate, index)
                meta = json.loads(index.with_suffix(".json").read_text(encoding="utf-8"))
                if _sha(index) != meta["sha256"]:
                    raise ValueError(f"Pinned index checksum mismatch: {index}")
                clean, crs, transform, sources = _index(index)
                # The FULL local index deliberately retains absent tile paths:
                # querying an uncached tile must error, never become valid zero.
                _atomic(cache / prop / f"{layer}.vrt", ET.tostring(clean))
                region = None if bbox is None else transform_bounds("EPSG:4326", crs, *bbox, densify_pts=101)
                seen = set()
                for name, source, bounds in sources:
                    if name in seen:
                        continue
                    seen.add(name)
                    if region is not None and not (bounds[0] < region[2] and bounds[2] > region[0]
                                                   and bounds[1] < region[3] and bounds[3] > region[1]):
                        continue
                    summary["selected"] += 1
                    target = cache / prop / str(name)
                    receipt = target.with_suffix(".json")
                    if target.exists() and receipt.exists():
                        try:
                            old = json.loads(receipt.read_text(encoding="utf-8"))
                        except (ValueError, OSError):
                            old = {}  # An incomplete receipt is not a valid cache hit.
                        if old.get("sha256") == _sha(target) and old.get("index_sha256") == meta["sha256"]:
                            summary["reused"] += 1
                            continue
                    if dry_run or (max_tiles is not None and summary["downloaded"] + len(summary["failed"]) >= max_tiles):
                        summary["deferred"] += 1
                        continue
                    url = urljoin(index_url, name.as_posix())
                    candidate = target.with_suffix(".download")
                    try:
                        info = _get(url, candidate, attempts, retry_delay)
                        _validate(candidate, source, crs, transform, bounds)
                        info.update(sha256=_sha(candidate), size_bytes=candidate.stat().st_size,
                                    index_sha256=meta["sha256"])
                        os.replace(candidate, target)
                        _json(receipt, info)
                        summary["downloaded"] += 1
                        consecutive_failures = 0
                        print(f"[SoilGrids cache] downloaded {prop}/{name}", flush=True)
                    except (requests.RequestException, OSError, ValueError) as exc:
                        summary["failed"].append({"url": url, "error": str(exc)})
                        consecutive_failures += 1
                        if consecutive_failures >= max_failures:
                            summary["aborted"] = True
                            _json(cache / "last_run.json", summary)
                            return summary
                print(f"[SoilGrids cache] {layer}: {summary['selected']} selected so far", flush=True)
        _json(cache / "last_run.json", summary)
        return summary
    finally:
        release_input_lock(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--bbox", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    scope.add_argument("--world", action="store_true")
    parser.add_argument("--properties", nargs="+", choices=PROPERTIES)
    parser.add_argument("--depths", nargs="+", choices=DEPTHS)
    parser.add_argument("--max-tiles", type=int)
    parser.add_argument("--max-failures", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = vars(parser.parse_args())
    args.pop("world")
    result = download_soilgrids_cache(**args)
    print(json.dumps(result, indent=2))
    return 2 if result["failed"] or (result["deferred"] and not result["dry_run"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
