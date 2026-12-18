"""Neutral provider data. Missing values stay NaN until native serialization."""
import hashlib
import json
from pathlib import Path
import time
import urllib.request
import urllib.parse
import urllib.error
import numpy as np
import pandas as pd


def _get_json(url, cache_dir, retries=3):
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()
    path = cache / (key + '.json')
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            path.unlink()
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                data = json.load(r)
            # Unique temporary file avoids races among independently scheduled cells.
            import tempfile, os
            with tempfile.NamedTemporaryFile('w', dir=cache, delete=False) as f:
                json.dump(data, f)
                tmp = f.name
            os.replace(tmp, path)
            return data
        except (urllib.error.URLError, TimeoutError, ValueError):
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def _numeric_frame(df, columns):
    """Return a normalized copy; preserve provider metadata and caller inputs."""
    normalized = df.copy()
    for column in columns:
        normalized[column] = pd.to_numeric(df[column], errors='coerce')
    return normalized


def validate_weather(df):
    required = ['date', 'tmax_c', 'tmin_c', 'radiation_mj_m2', 'rain_mm']
    if set(required) - set(df.columns) or df.empty:
        raise ValueError('Weather requires dates, temperature, radiation and rainfall')
    df = _numeric_frame(df, required[1:])
    df[required[1:]] = df[required[1:]].replace([-999, -99, -9999], np.nan)
    dates = pd.to_datetime(df.date, errors='coerce')
    if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError('Weather dates must be unique, valid and sorted')
    if len(df) > 1 and not dates.diff().iloc[1:].eq(pd.Timedelta(days=1)).all():
        raise ValueError('Weather must cover consecutive calendar days')
    df['date'] = dates
    vals = df[required[1:]].to_numpy(float)
    if not np.isfinite(vals).all():
        raise ValueError('Missing core weather forcing')
    if (df.tmin_c > df.tmax_c).any() or (df.rain_mm < 0).any() or (df.radiation_mj_m2 < 0).any():
        raise ValueError('Physically invalid weather forcing')
    if (df.tmin_c < -90).any() or (df.tmax_c > 65).any():
        raise ValueError('Temperature outside supported physical bounds')
    return df


def nasa_power(latitude, longitude, start, end, cache_dir, *, response=None):
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError('Invalid coordinates')
    mapping = {'T2M_MAX': 'tmax_c', 'T2M_MIN': 'tmin_c',
               'ALLSKY_SFC_SW_DWN': 'radiation_mj_m2', 'PRECTOTCORR': 'rain_mm'}
    begin, finish = pd.Timestamp(start), pd.Timestamp(end)
    if finish < begin:
        raise ValueError('end precedes start')
    query = urllib.parse.urlencode(dict(parameters=','.join(mapping), community='AG',
        latitude=latitude, longitude=longitude, start=begin.strftime('%Y%m%d'),
        end=finish.strftime('%Y%m%d'), format='JSON'))
    url = 'https://power.larc.nasa.gov/api/temporal/daily/point?' + query
    data = response if response is not None else _get_json(url, cache_dir)
    params = data['properties']['parameter']
    dates = pd.date_range(begin, finish)
    df = pd.DataFrame({'date': dates})
    for native, common in mapping.items():
        df[common] = [params[native].get(day.strftime('%Y%m%d'), np.nan) for day in dates]
    df.replace([-999, -99, -9999], np.nan, inplace=True)
    df.attrs['provenance'] = {'provider': 'NASA POWER', 'url': url, 'latitude': latitude, 'longitude': longitude}
    return validate_weather(df)


def validate_soil(df):
    columns = ['top_mm', 'bottom_mm', 'bulk_density_g_cm3', 'll15', 'dul', 'sat', 'soc_percent']
    if df.empty or set(columns) - set(df):
        raise ValueError('Incomplete soil profile')
    df = _numeric_frame(df, columns)
    if not np.isfinite(df[columns].to_numpy(float)).all():
        raise ValueError('Missing soil properties')
    if df.top_mm.iloc[0] != 0 or (df.bottom_mm <= df.top_mm).any() or not np.array_equal(df.top_mm.iloc[1:].to_numpy(), df.bottom_mm.iloc[:-1].to_numpy()):
        raise ValueError('Soil layers must be contiguous from the surface')
    if ((df.ll15 < 0) | (df.ll15 >= df.dul) | (df.dul >= df.sat) | (df.sat > 1)).any():
        raise ValueError('Soil water bounds must satisfy 0 <= LL15 < DUL < SAT <= 1')
    if ((df.bulk_density_g_cm3 <= 0) | (df.bulk_density_g_cm3 > 3) | (df.soc_percent < 0) | (df.soc_percent > 60)).any():
        raise ValueError('Invalid bulk density or soil carbon')
    return df


def read_soil_csv(path):
    df = validate_soil(pd.read_csv(path))
    df.attrs['provenance'] = {'provider': 'supplied profile', 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    return df


def soilgrids(latitude, longitude, cache_dir, *, response=None):
    """SoilGrids mean properties + the existing cropmodel_data pedotransfer function.

    Water limits are estimated, not measured. No crop extraction/root parameters
    or carbon-pool partitions are invented here.
    """
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise ValueError('Invalid coordinates')
    query = urllib.parse.urlencode({'lat': latitude, 'lon': longitude,
        'property': ['sand', 'clay', 'soc', 'bdod'], 'value': 'mean'}, doseq=True)
    url = 'https://rest.isric.org/soilgrids/v2.0/properties/query?' + query
    data = response if response is not None else _get_json(url, cache_dir)
    layers = {x['name']: x for x in data['properties']['layers']}
    rows = {}
    for prop in ('sand', 'clay', 'soc', 'bdod'):
        layer = layers[prop]
        for d in layer['depths']:
            depth = d['range']
            if depth.get('unit_depth', depth.get('unit')) != 'cm':
                raise ValueError('Expected SoilGrids depth in cm')
            limits = pd.to_numeric(pd.Series([depth['top_depth'], depth['bottom_depth']]), errors='coerce')
            if not np.isfinite(limits).all():
                raise ValueError('SoilGrids profile has invalid layer depths')
            key = tuple(limits * 10)
            row = rows.setdefault(key, {'top_mm': key[0], 'bottom_mm': key[1]})
            value = pd.to_numeric(d['values']['mean'], errors='coerce')
            if value is None or not np.isfinite(value):
                raise ValueError('SoilGrids profile has missing data')
            # Native SoilGrids: sand/clay g/kg; SOC dg/kg; bdod cg/cm3.
            divisor = {'sand': 10, 'clay': 10, 'soc': 100, 'bdod': 100}[prop]
            row[{'sand': 'sand_percent', 'clay': 'clay_percent', 'soc': 'soc_percent', 'bdod': 'bulk_density_g_cm3'}[prop]] = value / divisor
    from cropmodel_data.soil_hydraulics import resolve_layer
    hydraulic_records = []
    for row in rows.values():
        physics = resolve_layer(dict(sand=row['sand_percent'], clay=row['clay_percent'],
                                     soc_pct=row['soc_percent'], bdod=row['bulk_density_g_cm3']))
        hydraulic_records.append(physics['hydraulic_provenance'])
        row.update(ll15=physics['SLLL'], dul=physics['SDUL'], sat=physics['SSAT'])
    df = validate_soil(pd.DataFrame([rows[k] for k in sorted(rows)]))
    df.attrs['provenance'] = {'provider': 'SoilGrids mean', 'url': url, 'hydraulics': 'Saxton-Rawls 2006; shared hydraulic policy', 'estimated': ['ll15', 'dul', 'sat'], 'hydraulic_records': hydraulic_records}
    return df
