"""Content identity for optional boundary-intersecting cell grids."""
from pathlib import Path
import hashlib
import math


def _sha256_stream(stream) -> str:
    """SHA-256 of a binary stream (hashlib.file_digest needs Python 3.11)."""
    import hashlib
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def grid_boundary_key(config, base):
    """Return an R/Python-identical key; legacy centre selection returns ''."""
    mode=config.get('grid_boundary_selection','centre_inside')
    if mode not in ('centre_inside','cell_intersection'):
        raise ValueError('grid_boundary_selection must be centre_inside or cell_intersection')
    if mode=='centre_inside':return ''
    width=config.get('master_grid_coverage_spacing_m')
    width=float(config.get('grid_spacing_meters',1000) if width is None else width)
    if not math.isfinite(width) or width<float(config.get('grid_spacing_meters',1000)):
        raise ValueError('master_grid_coverage_spacing_m must cover the target grid width')
    defaults=dict(grid_spacing_meters=1000,use_master_grid=False,master_grid_spacing_meters=1000,
                  master_grid_crs='EPSG:6933',master_grid_origin_x=0,master_grid_origin_y=0,
                  master_grid_phase_row=0,master_grid_phase_col=0,enable_boundary_filter=True,
                  boundary_filter_column='NAME',state_name_filter=[])
    def scalar(v):
        if isinstance(v,bool):return str(v).lower()
        if isinstance(v,(float,int)):return f'{float(v):.17g}'
        return str(v)
    fields={k:''.join(f'{len(scalar(item).encode("utf-8"))}:{scalar(item)}' for item in v)
            if isinstance(v,(list,tuple)) else scalar(v)
            for k,d in defaults.items() for v in [config.get(k,d)]}
    fields.update(grid_boundary_selection=mode,master_grid_coverage_spacing_m=f'{width:.17g}')
    base=Path(base)
    directory=Path(config.get('shapefile_dir',str(base/'shapefile')))
    if not directory.is_absolute():directory=base/directory
    shape=directory/config.get('boundary_shapefile_name','tl_2024_us_state.shp')
    for ext in ('.shp','.dbf','.prj'):
        with shape.with_suffix(ext).open('rb') as f:fields[ext]=_sha256_stream(f)
    payload=''.join(k+'='+fields[k]+'\n' for k in sorted(fields))
    return 'bi'+hashlib.sha256(payload.encode('utf-8')).hexdigest()[:15]
