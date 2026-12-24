"""Persistent per-input retrieval provenance; coordinates describe requests.

Native provider pixels/stations may differ; do not label request coordinates as
observed station or native-raster centres. Unknown legacy cache origins stay null.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile


def _sha256_stream(stream) -> str:
    """SHA-256 of a binary stream (hashlib.file_digest needs Python 3.11)."""
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def input_digest(path):
    with Path(path).open('rb') as stream:
        return _sha256_stream(stream)


def read_sampling_record(output, point_id, extension):
    target = Path(output)/(str(point_id)+extension)
    path = Path(output)/'sampling_provenance'/(str(point_id)+'.json')
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get('input_sha256') != (input_digest(target) if target.exists() else None): return None
        return record
    except (OSError,ValueError):
        return None


def write_sampling_record(output, point_id, extension, *, provider, requested,
                          sampled=None, distance=None, fallback=None, status,
                          reason='', cell_id=None, sampling_method=None):
    folder = Path(output)/'sampling_provenance'; folder.mkdir(parents=True,exist_ok=True)
    target = Path(output)/(str(point_id)+extension)
    record = dict(schema=1,point_id=str(point_id),cell_id=cell_id,sampling_method=sampling_method,
        layer='soil' if extension=='.SOL' else 'weather',provider=provider,status=status,reason=reason,
        requested_longitude=float(requested[0]),requested_latitude=float(requested[1]),
        sampled_longitude=None if sampled is None else float(sampled[0]),
        sampled_latitude=None if sampled is None else float(sampled[1]),
        fallback_distance_m=distance,fallback_applied=fallback,
        coordinate_basis='provider_request_not_native_pixel',
        input_sha256=input_digest(target) if target.exists() else None)
    fd, temp = tempfile.mkstemp(prefix='.record-',dir=folder)
    try:
        with os.fdopen(fd,'w') as stream: json.dump(record,stream,allow_nan=False)
        os.replace(temp,folder/(str(point_id)+'.json'))
    finally:
        Path(temp).unlink(missing_ok=True)
    return record


def sampling_provenance(output, ids, layer):
    """One row per requested ID, including explicit unknown cached provenance."""
    import pandas as pd
    keys=('status','fallback_applied','fallback_distance_m','requested_longitude',
          'requested_latitude','sampled_longitude','sampled_latitude','reason')
    rows=[]
    for ident in ids:
        record=read_sampling_record(output,ident,'.SOL' if layer=='soil' else '.WTH') or {}
        rows.append(dict(point_id=str(ident),**{layer+'_'+k:record.get(k,'unknown' if k=='status' else None) for k in keys}))
    return pd.DataFrame(rows)


def constrain_candidates(candidates, grid_row, point_id, settings):
    """Filter to original clipped cell/stratum and optional cropland mask."""
    if not candidates: return candidates
    path=settings.get('cell_file')
    if path:
        import geopandas as gpd
        from shapely.geometry import Point
        cells=gpd.read_file(path,layer='sample_support').to_crs(4326)
        cells=cells[cells.point_id.astype(str)==str(point_id)]
        if len(cells)!=1: raise ValueError('Missing/duplicate immutable sample support: '+str(point_id))
        geometry=cells.geometry.iloc[0]
        candidates=[c for c in candidates if geometry.covers(Point(c[0],c[1]))]
    mask=settings.get('eligibility_mask')
    if mask and candidates:
        import rasterio
        from pyproj import Transformer
        with rasterio.open(mask) as src:
            transform=Transformer.from_crs(4326,src.crs,always_xy=True)
            xy=[transform.transform(c[0],c[1]) for c in candidates]
            values=list(src.sample(xy,indexes=1,masked=True))
            candidates=[c for c,v in zip(candidates,values) if not __import__("numpy").ma.is_masked(v[0]) and v[0] in settings['eligibility_values']]
    return candidates
