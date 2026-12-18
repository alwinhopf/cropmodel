"""Geographic DayCent studies with shared providers, isolated templates and maps.

Study files contain explicit paths, native schedule headers and soil properties.
They can be prepared once and dispatched on a workstation or MPI cluster.
"""
from dataclasses import asdict
from pathlib import Path
import json
import re
import hashlib
import pandas as pd
from .core import RunSpec, run_grid, canonical
from .daycent import write_daycent_schedule


def _load(config):
    if isinstance(config, dict):
        return dict(config), Path.cwd()
    path = Path(config).resolve()
    if path.suffix.lower() == '.json':
        obj = json.loads(path.read_text(encoding='utf-8-sig'))
    else:
        import yaml
        obj = yaml.safe_load(path.read_text(encoding='utf-8-sig'))
    if not isinstance(obj, dict): raise ValueError('Study config must be an object')
    return obj, path.parent


def _path(value, base):
    p = Path(value).expanduser()
    return p.resolve() if p.is_absolute() else (base / p).resolve()


def _expand(obj, row, base):
    if isinstance(obj, dict): return {k: _expand(v, row, base) for k, v in obj.items()}
    if isinstance(obj, list): return [_expand(v, row, base) for v in obj]
    if isinstance(obj, str):
        for name, value in row.items(): obj = obj.replace('{' + str(name) + '}', str(value))
    return obj


def _points(cfg, base):
    import geopandas as gpd
    def read_geometry(path):
        if path.suffix.lower() in ('.json', '.geojson'):
            return gpd.GeoDataFrame.from_features(json.loads(path.read_text(encoding="utf-8"))['features'], crs=4326)
        return gpd.read_file(path)
    if cfg.get('points'):
        frame = pd.DataFrame(cfg['points'])
    elif cfg.get('points_file'):
        path = _path(cfg['points_file'], base)
        if path.suffix.lower() == '.csv':
            frame = pd.read_csv(path, dtype={'site_id': str})
        else:
            frame = read_geometry(path)
            if frame.crs is None: raise ValueError('Point geometry requires an explicit CRS')
            frame = frame.to_crs(4326)
            if not frame.geometry.geom_type.eq('Point').all(): raise ValueError('Supply point geometry')
            frame['longitude'], frame['latitude'] = frame.geometry.x, frame.geometry.y
    elif cfg.get('boundary_file'):
        boundary = read_geometry(_path(cfg['boundary_file'], base))
        if boundary.crs is None: raise ValueError('Boundary needs a CRS')
        crs = cfg.get('grid_crs', 'EPSG:6933')
        projected = boundary.to_crs(crs)
        from pyproj import CRS
        if not CRS(crs).is_projected or any(a.unit_name != 'metre' for a in CRS(crs).axis_info):
            raise ValueError('Grid spacing requires a projected CRS in metres')
        spacing = float(cfg['spacing_m'])
        if spacing <= 0: raise ValueError('Grid spacing must be positive')
        import numpy as np
        from shapely.geometry import Point
        polygon = projected.geometry.union_all()
        xmin, ymin, xmax, ymax = projected.total_bounds
        geometries = [Point(x, y) for x in np.arange(xmin + spacing/2, xmax, spacing)
                      for y in np.arange(ymin + spacing/2, ymax, spacing) if polygon.covers(Point(x, y))]
        frame = gpd.GeoDataFrame({'site_id': [f'cell{i+1}' for i in range(len(geometries))]}, geometry=geometries, crs=crs).to_crs(4326)
        frame['longitude'], frame['latitude'] = frame.geometry.x, frame.geometry.y
    else:
        raise ValueError('Provide points, points_file or boundary_file')
    frame = frame.rename(columns={'ID': 'site_id', 'LAT': 'latitude', 'LONG': 'longitude'})
    if frame.empty or set(['site_id', 'latitude', 'longitude']) - set(frame): raise ValueError('Grid requires site_id, latitude, longitude')
    if frame.site_id.isna().any(): raise ValueError('Missing site IDs')
    frame.site_id = frame.site_id.astype(str)
    if frame.site_id.duplicated().any() or not frame.site_id.map(lambda x: bool(re.fullmatch(r'[A-Za-z0-9_-]+', x))).all():
        raise ValueError('Site IDs must be unique simple names')
    frame.latitude = pd.to_numeric(frame.latitude, errors='coerce')
    frame.longitude = pd.to_numeric(frame.longitude, errors='coerce')
    if not frame.latitude.between(-90, 90).all() or not frame.longitude.between(-180, 180).all(): raise ValueError('Invalid coordinates')
    if cfg.get('mask_file'):
        if not cfg.get('mask_year'): raise ValueError('Record the source year of the cropland mask')
        import rasterio
        import numpy as np
        from pyproj import Transformer
        with rasterio.open(_path(cfg['mask_file'], base)) as raster:
            transformer = Transformer.from_crs(4326, raster.crs, always_xy=True)
            positions = [transformer.transform(r.longitude, r.latitude) for r in frame.itertuples()]
            values = [v[0] for v in raster.sample(positions, masked=True)]
            classes = cfg['mask_classes']
            keep = [not np.ma.is_masked(v) and v in classes for v in values]
            frame = frame.loc[keep].copy()
        if frame.empty: raise ValueError('Mask removed every grid point')
    return pd.DataFrame(frame.drop(columns='geometry', errors='ignore'))


def _input(descriptor, kind, row, base, cache):
    import cropmodel_data as data
    descriptor = _expand(descriptor, row, base)
    format = descriptor.get('format', 'csv')
    if format == 'provider':
        function = descriptor['function']
        allowed = [x for x in data.__all__ if x.startswith('process_weather_' if kind == 'weather' else 'process_soils_')]
        allowed += ['nasa_power'] if kind == 'weather' else ['soilgrids']
        if function not in allowed: raise ValueError('Unknown shared provider')
        arguments = dict(descriptor.get('arguments', {}))
        if function in ('nasa_power', 'soilgrids'):
            arguments = {'latitude': float(row['latitude']), 'longitude': float(row['longitude']),
                         'cache_dir': str(cache), **arguments}
        # Provider arguments are explicit; legacy batch functions receive their
        # native point/path arguments. Returned DSSAT files are read below.
        result = getattr(data, function)(**arguments)
        if isinstance(result, pd.DataFrame): return result
        descriptor = {**descriptor, 'format': descriptor['output_format'], 'path': descriptor['output_path']}
        format = descriptor['format']
    path = _path(descriptor['path'], base)
    if format == 'daycent':
        return data.read_daycent_weather(path, descriptor.get('driver', 0)) if kind == 'weather' else data.read_daycent_soil(path)
    if format == 'dssat':
        return data.read_dssat_weather(path) if kind == 'weather' else data.read_dssat_soil(path, soil_id=descriptor.get('soil_id'))
    if format == 'csv':
        df = pd.read_csv(path)
        df.attrs['provenance'] = {'source_file': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        return df
    raise ValueError('Input format must be csv, dssat, daycent or provider')


def prepare_daycent_study(config):
    from cropmodel_data import stage_daycent_inputs, daycent_soil_from_profile, refine_daycent_soil
    cfg, base = _load(config)
    output = _path(cfg['output_dir'], base)
    output.mkdir(parents=True, exist_ok=True)
    points = _points(cfg, base)
    identity = hashlib.sha256(canonical(cfg).encode()).hexdigest()[:16]
    bundle_root = output / 'inputs' / identity
    if bundle_root.exists():
        # New directories prevent a preparation from silently changing inputs
        # used by already dispatched cluster tasks.
        import time
        bundle_root = output / 'inputs' / (identity + '-' + str(time.time_ns()))
    bundle_root.mkdir(parents=True)
    executable = str(_path(cfg['executable'], base))
    template = _path(cfg['template_dir'], base)
    specs, failures = [], []
    for _, point in points.iterrows():
        row = point.to_dict()
        try:
            weather = _input(cfg['weather'], 'weather', row, base, output / 'provider-cache' / row['site_id'])
            soil = _input(cfg['soil'], 'soil', row, base, output / 'provider-cache' / row['site_id'])
            soil = daycent_soil_from_profile(soil, _expand(cfg.get('soil_properties', {}), row, base), cfg.get('soc_to_organic_matter_factor'))
            if cfg.get('soil_boundaries_mm'):
                soil = refine_daycent_soil(soil, cfg['soil_boundaries_mm'])
            options = _expand(cfg.get('options', {}), row, base)
            stages = cfg.get('schedules', [])
            destination = bundle_root / row['site_id']
            staged = stage_daycent_inputs(template, destination, weather, soil, cfg['site_file'],
                float(row['latitude']), float(row['longitude']), cfg.get('weather_file', 'weather.wth'),
                cfg.get('driver', 0), _expand(cfg.get('site_values', {}), row, base), cfg.get('longitude_convention', 'east_positive'))
            if stages:
                initialization = []
                previous = None
                for stage in stages:
                    schedule = _expand(stage, row, base)
                    filename = schedule['file']
                    from .core import inside
                    write_daycent_schedule(_path(schedule['header_template'], base), inside(destination, filename),
                        schedule['start_year'], schedule['end_year'], cfg['site_file'], staged['weather_file'],
                        schedule['events'], schedule.get('repeat_years'), schedule.get('weather_choice', 'Y'),
                        schedule.get('output_interval', 1), schedule.get('output_start_year'))
                    entry = dict(schedule=filename, output_prefix=schedule['output_prefix'],
                                 restart=schedule.get('restart', previous), outfiles=schedule.get('outfiles'))
                    initialization.append(entry)
                    previous = schedule['output_prefix']
                final = initialization.pop()
                options.update(initialization=initialization, output_prefix=final['output_prefix'], restart=final['restart'], outfiles=final['outfiles'])
                entrypoint = final['schedule']
            else:
                entrypoint = cfg['entrypoint']
            if options.get('list_executable'): options['list_executable'] = str(_path(options['list_executable'], base))
            spec = RunSpec('daycent', row['site_id'], str(destination), entrypoint, [executable] + list(cfg.get('command_args', [])),
                           cfg['mappings'], cfg.get('parameters', []), cfg.get('theta', {}), options,
                           metadata={**row, 'site_id': row['site_id'], 'scenario_id': cfg.get('scenario_id', 'default')},
                           timeout=cfg.get('timeout', 300))
            spec.validate()
            specs.append(asdict(spec))
        except Exception as exc:
            failures.append({'site_id': row['site_id'], 'status': 'preparation_error', 'message': str(exc)})
    manifest = {'schema_version': 1, 'model': 'daycent', 'specs': specs, 'points': points.to_dict('records'),
                'preparation_failures': failures, 'cache_dir': str(output / 'runs'), 'output_dir': str(output),
                'workers': cfg.get('workers', 1), 'mask_year': cfg.get('mask_year')}
    path = bundle_root / 'manifest.json'
    path.write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding='utf-8')
    return {'manifest': str(path), 'prepared': len(specs), 'failures': failures}


def _publish(manifest, results):
    output = Path(manifest['output_dir']) / 'results'
    output.mkdir(exist_ok=True)
    rows = [row for result in results for row in result.records]
    records = pd.DataFrame(rows)
    statuses = pd.DataFrame([{'site_id': r.task_id, 'status': r.status, 'message': r.message} for r in results] + manifest['preparation_failures'])
    statuses.to_csv(output / 'status.csv', index=False)
    records.to_csv(output / 'records.csv', index=False)
    (output / 'results.json').write_text(json.dumps([asdict(r) for r in results], indent=2), encoding='utf-8')
    points = pd.DataFrame(manifest['points'])
    import geopandas as gpd
    geo = gpd.GeoDataFrame(points, geometry=gpd.points_from_xy(points.longitude, points.latitude), crs=4326)
    (output / 'sites.geojson').write_text(geo.to_json(drop_id=True), encoding='utf-8')
    maps = []
    if not records.empty:
        # Each date/cycle/variable gets its own layer; never average unrelated
        # years, management cycles or units into an unlabeled map.
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        for key, group in records.groupby(['scenario_id', 'simulation', 'treatment', 'cycle', 'kind', 'date', 'variable', 'unit'], dropna=False):
            if group.site_id.duplicated().any(): raise ValueError('Ambiguous geographic output identity')
            columns = ['site_id', 'value', 'variable', 'unit', 'cycle'] + [c for c in ('source_unit', 'carbon_fraction', 'soc_depth_cm', 'period_basis') if c in group]
            joined = geo.merge(group[columns], on='site_id', how='left')
            token = hashlib.sha256(str(key).encode()).hexdigest()[:12]
            path = output / f'map-{token}.geojson'
            path.write_text(joined.to_json(drop_id=True), encoding='utf-8')
            fig, ax = plt.subplots(figsize=(6, 4))
            scatter = ax.scatter(joined.longitude, joined.latitude, c=pd.to_numeric(joined.value, errors='coerce'), s=35)
            fig.colorbar(scatter, ax=ax, label=str(key[-1]))
            ax.set(xlabel='Longitude', ylabel='Latitude', title=f'{key[-2]} | cycle {key[3]} | {key[5]}')
            fig.tight_layout(); fig.savefig(output / f'map-{token}.png', dpi=150); plt.close(fig)
            maps.append({'identity': [None if pd.isna(x) else x for x in key], 'geojson': str(path)})
    (output / 'maps.json').write_text(json.dumps(maps, indent=2), encoding='utf-8')
    return {'results_dir': str(output), 'successful': sum(r.status in ('success', 'cached') for r in results),
            'failed': len(manifest['preparation_failures']) + sum(r.status not in ('success', 'cached') for r in results),
            'records': len(rows), 'maps': len(maps)}


def execute_daycent_manifest(path, workers=None):
    manifest = json.loads(Path(path).read_text(encoding='utf-8'))
    specs = [RunSpec(**s) for s in manifest['specs']]
    results = run_grid(specs, manifest['cache_dir'], manifest['workers'] if workers is None else workers)
    return _publish(manifest, results)


def run_daycent_study(config):
    prepared = prepare_daycent_study(config)
    cfg, _ = _load(config)
    if cfg.get('prepare_only'): return prepared
    return {**prepared, **execute_daycent_manifest(prepared['manifest'])}
