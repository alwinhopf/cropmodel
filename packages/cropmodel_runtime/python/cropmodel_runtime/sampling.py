"""Deterministic cropland sampling, independent of providers and recovery.

Cells are immutable squares in a metric equal-area CRS, clipped to the domain.
Raster pixel centres define support (not fractional boundary-pixel coverage).
Unknown raster area is reported, never extrapolated as observed cropland.
"""
from pathlib import Path
import json
import numpy as np

SAMPLING_VERSION = "crop-sampling-v1"
STRATEGIES = ("grid_anchor", "nearest_cropland", "cropland_centroid_snap", "cropland_stratified")

SIGNATURE_DEFAULTS = dict(sampling_strategy="grid_anchor", sampling_strata=5,
    sampling_cell_crs="EPSG:5070", sampling_mask_year=2024, grid_spacing_meters=1000,
    cropland_min_fraction=0, cropland_clip_to_boundary=True, cropland_classes=[82],
    use_master_grid=False, master_grid_spacing_meters=1000, master_grid_crs="EPSG:6933",
    master_grid_origin_x=0, master_grid_origin_y=0, master_grid_phase_row=0, master_grid_phase_col=0,
    enable_boundary_filter=True, boundary_filter_column="NAME", state_name_filter=[])


def _sha256_stream(stream) -> str:
    """SHA-256 of a binary stream (hashlib.file_digest needs Python 3.11)."""
    import hashlib
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def sampling_grid_identity(config, base):
    """Cross-language content identity; no GPKG timestamps/serialization hashes."""
    import hashlib
    def scalar(value):
        if isinstance(value,bool): return "true" if value else "false"
        if isinstance(value,(int,float)): return f"{value:g}"
        return str(value)
    fields = {k: ",".join(scalar(v) for v in value) if isinstance(value,(list,tuple)) else scalar(value)
              for k, default in SIGNATURE_DEFAULTS.items() for value in [config.get(k,default)]}
    fields["version"] = SAMPLING_VERSION
    from .grid_boundary import grid_boundary_key
    boundary_key = grid_boundary_key(config, base)
    if boundary_key:
        fields['grid_boundary_key'] = boundary_key
    base = Path(base)
    raster = Path(config.get('cropland_raster_file',''))
    raster = raster if raster.is_absolute() else base/raster
    boundary = Path(config.get('shapefile_dir',str(base/'shapefile')))/config.get('boundary_shapefile_name','tl_2024_us_state.shp')
    if not boundary.is_absolute(): boundary = base/boundary
    for label,path in [('raster',raster)]+[(ext,boundary.with_suffix(ext)) for ext in ('.shp','.dbf','.prj')]:
        if not path.is_file(): raise FileNotFoundError('Sampling identity input missing: '+str(path))
        with path.open('rb') as f: fields[label] = _sha256_stream(f)
    text = '\n'.join(k+'='+fields[k] for k in sorted(fields))+'\n'
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def sampling_strategy(strategy=None, relocate_anchor=False):
    value = strategy or ("nearest_cropland" if relocate_anchor else "grid_anchor")
    if value not in STRATEGIES:
        raise ValueError("Unknown sampling_strategy: " + str(value))
    return value


def select_cropland_samples(xy, anchor, strategy, strata=5, with_bounds=False):
    """Return indices and area fractions; deterministic ties use x then y.

    Stratification recursively bisects the longest spatial axis at the median
    pixel count, then snaps each stratum's centroid. This is spatial quadrature,
    not probability sampling or a guarantee of environmental representativeness.
    """
    strategy = sampling_strategy(strategy)
    xy = np.asarray(xy, dtype=float).reshape(-1, 2)
    if not len(xy) or not np.isfinite(xy).all():
        raise ValueError("Finite nonempty cropland coordinates required")
    if int(strata) != strata or not 1 <= strata <= 32:
        raise ValueError("sampling_strata must be an integer in 1..32")
    def choose(ids, centre):
        d = ((xy[ids] - centre) ** 2).sum(axis=1)
        ties = ids[d == d.min()]
        return ties[np.lexsort((xy[ties, 1], xy[ties, 0]))[0]]
    ids = np.arange(len(xy))
    if strategy != "cropland_stratified":
        centre = anchor if strategy in ("nearest_cropland", "grid_anchor") else xy.mean(axis=0)
        return [(int(choose(ids, centre)), 1.0, (-np.inf,-np.inf,np.inf,np.inf))] if with_bounds else [(int(choose(ids, centre)), 1.0)]
    groups = [(ids, (-np.inf,-np.inf,np.inf,np.inf))]
    while len(groups) < min(int(strata), len(xy)):
        eligible = [i for i, (g, _) in enumerate(groups) if len(g) > 1]
        j = max(eligible, key=lambda i: (len(groups[i][0]), -i))
        g, bounds = groups.pop(j)
        axis = int(np.argmax(np.ptp(xy[g], axis=0)))
        g = g[np.lexsort((xy[g, 1-axis], xy[g, axis]))]
        cuts = np.flatnonzero(np.diff(xy[g,axis]) > 0)+1
        if not len(cuts):
            raise ValueError("Duplicate coordinates cannot form spatial strata")
        mid = int(cuts[np.argmin(abs(cuts-len(g)/2))])
        cut = (xy[g[mid-1],axis]+xy[g[mid],axis])/2
        left, right = list(bounds), list(bounds)
        left[axis+2] = cut; right[axis] = cut
        groups[j:j] = [(g[:mid],left), (g[mid:],right)]
    result = [(int(choose(g, xy[g].mean(axis=0))), len(g)/len(xy), b) for g,b in groups]
    return result if with_bounds else [(i,w) for i,w,_ in result]


def build_sampling_grid(points, raster_file, grid_spacing_m, classes, *,
                        strategy="grid_anchor", strata=5, min_fraction=0,
                        boundary=None, clip_to_boundary=True, cell_crs="EPSG:5070",
                        id_col="ID", output_path=None, mask_year=None):
    import geopandas as gpd
    import rasterio
    from rasterio.mask import mask
    from rasterio.features import geometry_mask
    import shapely
    from shapely.geometry import box, Point, mapping
    from pyproj import CRS, Transformer
    strategy = sampling_strategy(strategy)
    if not 0 <= min_fraction <= 1 or grid_spacing_m <= 0 or not classes:
        raise ValueError("Invalid cell size, fraction or cropland classes")
    crs = CRS.from_user_input(cell_crs)
    if 'BND_MODE' in points and points.BND_MODE.eq('cell_intersection').any():
        if (not points.BND_MODE.eq('cell_intersection').all() or 'GRID_CRS' not in points
                or any(CRS.from_user_input(value)!=crs for value in points.GRID_CRS.unique())):
            raise ValueError('Intersection grid cell CRS must match sampling_cell_crs')
    if not crs.is_projected or any(abs(a.unit_conversion_factor-1) > 1e-9 for a in crs.axis_info):
        raise ValueError("sampling_cell_crs must be a metric equal-area projection")
    method = (crs.coordinate_operation.method_name if crs.coordinate_operation else '').lower()
    if not any(word in method for word in ('equal area','equal-area','equal earth','mollweide','sinusoidal')):
        raise ValueError("sampling_cell_crs must be an equal-area projection")
    metric = points.to_crs(crs)
    domain = None
    if clip_to_boundary:
        if boundary is None or boundary.empty:
            raise ValueError("Boundary required when cropland_clip_to_boundary is true")
        domain = boundary.to_crs(crs).geometry.union_all()
    records, cells, strata_cells = [], [], []
    with rasterio.open(raster_file) as src:
        if src.crs is None or not src.crs.is_projected:
            raise ValueError("Cropland raster requires a projected metric CRS")
        to_raster = Transformer.from_crs(crs, src.crs, always_xy=True).transform
        to_metric = Transformer.from_crs(src.crs, crs, always_xy=True).transform
        to_wgs = Transformer.from_crs(crs, 4326, always_xy=True).transform
        half = grid_spacing_m / 2
        for _, row in metric.sort_values(id_col).iterrows():
            ident = str(row[id_col])
            anchor = row.geometry
            cell = box(anchor.x-half, anchor.y-half, anchor.x+half, anchor.y+half)
            if domain is not None:
                cell = cell.intersection(domain)
            if cell.is_empty:
                continue
            area = cell.area / 10000
            raster_cell = shapely.transform(
                cell, lambda xy: np.column_stack(to_raster(xy[:, 0], xy[:, 1]))
            )
            crop_xy = np.empty((0, 2)); frac = 0.; known = 0.
            try:
                arr, affine = mask(src, [mapping(raster_cell)], crop=True, filled=False)
            except ValueError:  # No spatial overlap; unknown, not noncropland.
                arr = None
            if arr is not None:
                data = arr[0]
                inside = geometry_mask([mapping(raster_cell)], data.shape, affine, invert=True)
                valid = inside & ~np.ma.getmaskarray(data)
                crop = valid & np.isin(data.data, classes)
                # Whole-cell denominator includes nodata and off-raster area.
                pixel_area = abs(affine.a*affine.e-affine.b*affine.d)
                denominator = max(float(inside.sum()), raster_cell.area/pixel_area)
                if denominator:
                    frac = float(crop.sum()/denominator)
                    known = float(valid.sum()/denominator)
                rr, cc = np.where(crop)
                if len(rr):
                    xx, yy = rasterio.transform.xy(affine, rr, cc, offset="center")
                    xx, yy = to_metric(xx, yy)
                    crop_xy = np.column_stack([xx, yy])
                    # geometry_mask already restricts centres to the clipped cell.
                    # Avoid materializing millions of point geometries on coarse grids.
            crop_ha = area * frac
            eligible = len(crop_xy) > 0 and frac > 0 and frac >= min_fraction
            cells.append(dict(cell_id=ident, cell_ha=area, cell_crop=crop_ha,
                              known_frac=known, retained=int(eligible), geometry=cell))
            if not eligible:
                continue
            chosen = select_cropland_samples(crop_xy, [anchor.x, anchor.y], strategy, strata, with_bounds=True)
            lon0, lat0 = to_wgs(anchor.x, anchor.y)
            for h, (index, weight, bounds) in enumerate(chosen, 1):
                target = anchor if strategy == "grid_anchor" else Point(*crop_xy[index])
                sample_id = ident
                if strategy == "cropland_stratified":
                    if not ident.isdigit() or int(ident)*int(strata)+h > 99999999:
                        raise ValueError("Stratified DSSAT IDs exceed eight digits or cell ID is nonnumeric")
                    sample_id = f"{int(ident)*int(strata)+h:08d}"
                rec = row.drop(labels=[metric.geometry.name]).to_dict()
                lon, lat = to_wgs(target.x, target.y)
                rec.update({id_col:sample_id, "cell_id":ident, "samp_meth":strategy,
                    "samp_ver":SAMPLING_VERSION, "stratum":h, "sample_n":len(chosen),
                    "weight_ha":crop_ha*weight, "cell_crop":crop_ha,
                    "crop_ha":crop_ha*weight, "cell_ha":area, "full_ha":grid_spacing_m**2/10000,
                    "crop_frac":frac, "crop_pct":100*frac, "known_frac":known,
                    "orig_lon":lon0,"orig_lat":lat0,"LONG":lon,"LAT":lat,
                    "anchor_mv":int(target.distance(anchor)>1e-8),
                    "anchor_km":target.distance(anchor)/1000, "geometry":target})
                records.append(rec)
                b = np.array(bounds)
                cb = np.array(cell.bounds)
                b[:2] = np.maximum(b[:2], cb[:2]); b[2:] = np.minimum(b[2:], cb[2:])
                strata_cells.append(dict(point_id=sample_id,cell_id=ident,geometry=cell.intersection(box(*b))))
    if not records:
        raise ValueError("Cropland sampling retained no cells")
    out = gpd.GeoDataFrame(records, crs=crs).to_crs(points.crs)
    cell_frame = gpd.GeoDataFrame(cells, crs=crs)
    if output_path:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out.to_file(output_path, index=False)
        cell_frame.to_file(output_path.with_suffix(".cells.gpkg"), layer="cells", driver="GPKG", index=False)
        gpd.GeoDataFrame(strata_cells,crs=crs).to_file(output_path.with_suffix(".cells.gpkg"), layer="sample_support", driver="GPKG", index=False)
        audit = dict(algorithm=SAMPLING_VERSION, sampling_method=strategy,
                     mask_file=str(Path(raster_file).resolve()),mask_year=mask_year,
                     classes=list(classes),cell_crs=str(cell_crs),strata=int(strata),
                     area_basis='raster_pixel_centres_unknown_area_not_extrapolated',
                     total_cropland_ha=float(cell_frame.cell_crop.sum()),
                     excluded_cropland_ha=float(cell_frame.loc[cell_frame.retained==0,"cell_crop"].sum()),
                     unknown_area_ha=float((cell_frame.cell_ha*(1-cell_frame.known_frac)).sum()))
        from .cell_geometry import audit_cells
        audit.update(audit_cells(cell_frame,boundary if clip_to_boundary else None))
        if 'BND_MODE' in points:
            audit['grid_boundary_selection'] = str(points.BND_MODE.iloc[0])
            audit['coverage_spacing_m'] = float(points.COVER_M.iloc[0])
        output_path.with_suffix(".sampling.json").write_text(json.dumps(audit, indent=2)+"\n", encoding="utf-8")
    return out, cell_frame
