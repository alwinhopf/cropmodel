"""Revision 491 native inputs. Units and study-dependent properties are explicit.

Formats follow the supplied February 2024 DayCent manual, tables 2 and 3.
No carbon-pool partition, crop root profile or management regime is inferred.
"""
from pathlib import Path
import json
import re
import shutil
import numpy as np
import pandas as pd
from .bundles import inside, digest


SOIL_COLUMNS = ['top_mm', 'bottom_mm', 'bulk_density_g_cm3', 'dul', 'll15',
                'evaporation_fraction', 'root_fraction', 'sand_fraction',
                'clay_fraction', 'organic_matter_fraction', 'minimum_water_adjustment',
                'ksat_cm_s', 'ph']
DRIVERS = {0: [], 1: ['radiation_mj_m2', 'relative_humidity_percent', 'wind_m_s'],
           4: ['daytime_radiation_w_m2', 'evi']}


def _numeric(df, columns):
    if df.empty or set(columns) - set(df):
        raise ValueError('Missing DayCent columns: ' + str(sorted(set(columns) - set(df))))
    result = df.copy()
    for c in columns:
        result[c] = pd.to_numeric(result[c], errors='coerce')
    if not np.isfinite(result[columns].to_numpy(float)).all():
        raise ValueError('Nonfinite DayCent input')
    return result


def validate_daycent_weather(df, driver=0, full_years=True):
    if driver not in DRIVERS:
        raise ValueError('Revision 491 supports base (0), PET (1) or EVI (4) drivers')
    if 'date' not in df:
        raise ValueError('Weather requires date')
    result = _numeric(df, ['tmax_c', 'tmin_c', 'rain_mm'] + DRIVERS[driver])
    dates = pd.to_datetime(result.date, errors='coerce')
    if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
        raise ValueError('Weather dates must be sorted, unique and valid')
    if not dates.eq(dates.dt.normalize()).all():
        raise ValueError('Weather dates must be calendar days without a time')
    if not dates.diff().iloc[1:].eq(pd.Timedelta(days=1)).all():
        raise ValueError('Weather requires consecutive days, including leap days')
    if full_years and (dates.iloc[0].strftime('%m-%d') != '01-01' or dates.iloc[-1].strftime('%m-%d') != '12-31'):
        raise ValueError('DayCent weather must cover complete calendar years')
    if (result.tmin_c > result.tmax_c).any() or (result.rain_mm < 0).any() or (result.tmin_c < -90).any() or (result.tmax_c > 65).any():
        raise ValueError('Invalid DayCent temperature or rainfall')
    if driver == 1 and ((result.radiation_mj_m2 < 0).any() or (result.wind_m_s < 0).any() or not result.relative_humidity_percent.between(0, 100).all()):
        raise ValueError('Invalid PET drivers')
    if driver == 4 and ((result.daytime_radiation_w_m2 < 0).any() or not result.evi.between(-1, 1).all()):
        raise ValueError('Invalid EVI drivers')
    result['date'] = dates
    return result


def _metadata(path, df, **metadata):
    Path(str(path) + '.provenance.json').write_text(json.dumps(
        {**df.attrs.get('provenance', {}), 'daycent_revision': 491, **metadata}, indent=2), encoding='utf-8')


def write_daycent_weather(df, path, driver=0, full_years=True):
    df = validate_daycent_weather(df, driver, full_years)
    lines = []
    for r in df.itertuples():
        d = pd.Timestamp(r.date)
        values = [d.day, d.month, d.year, d.day_of_year, r.tmax_c, r.tmin_c, r.rain_mm / 10]
        if driver == 1:
            values += [r.radiation_mj_m2 / .04184, r.relative_humidity_percent, r.wind_m_s / .44704]
        elif driver == 4:
            values += [r.daytime_radiation_w_m2, r.evi]
        lines.append(' '.join(str(int(v)) if i < 4 else f'{v:.10g}' for i, v in enumerate(values)))
    Path(path).write_text('\n'.join(lines) + '\n', encoding='ascii')
    _metadata(path, df, driver=driver, precipitation_unit='cm/day')
    return str(Path(path).resolve())


def read_daycent_weather(path, driver=0, full_years=True):
    if driver not in DRIVERS: raise ValueError('Unsupported DayCent weather driver')
    columns = ['day', 'month', 'year', 'doy', 'tmax_c', 'tmin_c', 'rain_mm'] + DRIVERS[driver]
    df = pd.read_csv(path, sep=r'\s+', header=None)
    if len(df.columns) != len(columns):
        raise ValueError('Weather column count differs from explicit driver')
    df.columns = columns
    df['date'] = pd.to_datetime(df[['year', 'month', 'day']], errors='coerce')
    if not (df.date.dt.day_of_year == df.doy).all():
        raise ValueError('Inconsistent DayCent day-of-year')
    df.rain_mm *= 10
    if driver == 1:
        df.radiation_mj_m2 *= .04184
        df.wind_m_s *= .44704
    df.attrs['provenance'] = {'source_file': str(Path(path).resolve()), 'sha256': digest(path)}
    return validate_daycent_weather(df, driver, full_years)


def validate_daycent_soil(df):
    df = _numeric(df, SOIL_COLUMNS)
    if df.top_mm.iloc[0] != 0 or (df.bottom_mm <= df.top_mm).any() or not np.allclose(df.top_mm.iloc[1:], df.bottom_mm.iloc[:-1], rtol=0, atol=1e-8):
        raise ValueError('DayCent soil needs contiguous layers from the surface')
    if ((df.ll15 < 0) | (df.ll15 >= df.dul) | (df.dul > 1)).any():
        raise ValueError('Soil water limits must satisfy 0 <= wilting < field capacity <= 1')
    fractions = ['evaporation_fraction', 'root_fraction', 'sand_fraction', 'clay_fraction', 'organic_matter_fraction']
    if not df[fractions].ge(0).all().all() or not df[fractions].le(1).all().all() or (df.sand_fraction + df.clay_fraction + df.organic_matter_fraction > 1).any():
        raise ValueError('Invalid soil fractions')
    if df.root_fraction.sum() > 1 + 1e-8 or df.evaporation_fraction.sum() > 1 + 1e-8:
        raise ValueError('Root and evaporation fractions must sum to at most one')
    if ((df.minimum_water_adjustment < 0) | (df.minimum_water_adjustment > df.ll15) | (df.ksat_cm_s <= 0) | (df.bulk_density_g_cm3 <= 0) | (df.bulk_density_g_cm3 > 3) | (df.ph <= 0) | (df.ph > 14)).any():
        raise ValueError('Invalid soil conductivity, pH, density or minimum water')
    return df


def daycent_soil_from_profile(df, properties=None, soc_to_organic_matter_factor=None):
    """Enrich neutral/provider layers with explicit crop/site properties.

    properties may supply a scalar or a value per input layer. SOC conversion
    is opt-in; no universal organic matter/carbon ratio is assumed.
    """
    result = df.copy()
    for key, value in (properties or {}).items():
        result[key] = value
    for prop in ('sand', 'clay'):
        if prop + '_fraction' not in result and prop + '_percent' in result:
            result[prop + '_fraction'] = pd.to_numeric(result[prop + '_percent'], errors='coerce') / 100
    if 'organic_matter_fraction' not in result and soc_to_organic_matter_factor is not None:
        if not np.isfinite(soc_to_organic_matter_factor) or soc_to_organic_matter_factor <= 0:
            raise ValueError('Supply a positive SOC-to-organic-matter factor')
        result['organic_matter_fraction'] = pd.to_numeric(result.soc_percent, errors='coerce') * soc_to_organic_matter_factor / 100
    result.attrs['provenance'] = {**df.attrs.get('provenance', {}), 'explicit_properties': properties or {},
                                'soc_to_organic_matter_factor': soc_to_organic_matter_factor}
    return validate_daycent_soil(result)


def write_daycent_soil(df, path):
    df = validate_daycent_soil(df)
    values = df[SOIL_COLUMNS].to_numpy(float)
    values[:, :2] /= 10
    Path(path).write_text('\n'.join(' '.join(f'{v:.10g}' for v in row) for row in values) + '\n', encoding='ascii')
    _metadata(path, df, depth_unit='cm', conductivity_unit='cm/s')
    return str(Path(path).resolve())


def refine_daycent_soil(df, boundaries_mm):
    """Split layers without merging or inventing a deeper profile.

    Root/evaporation fractions are divided in proportion to thickness, an
    explicit uniform-within-parent assumption recorded in provenance.
    """
    df = validate_daycent_soil(df)
    boundaries = np.asarray(boundaries_mm, dtype=float)
    original = np.r_[df.top_mm.iloc[0], df.bottom_mm.to_numpy()]
    if len(boundaries) < 2 or not np.isfinite(boundaries).all() or not (np.diff(boundaries) > 0).all() or boundaries[0] != 0 or boundaries[-1] != original[-1] or not all(np.isclose(boundaries, v).any() for v in original):
        raise ValueError('Refinement must retain every original boundary and the original depth')
    rows=[]
    for top, bottom in zip(boundaries[:-1], boundaries[1:]):
        parent = df[(df.top_mm <= top) & (df.bottom_mm >= bottom)]
        if len(parent) != 1: raise ValueError('Refinement cannot merge layers')
        row = parent.iloc[0].to_dict()
        fraction=(bottom-top)/(row['bottom_mm']-row['top_mm'])
        for field in ('root_fraction','evaporation_fraction'): row[field] *= fraction
        row.update(top_mm=top,bottom_mm=bottom)
        rows.append(row)
    result=pd.DataFrame(rows)
    result.attrs['provenance']={**df.attrs.get('provenance',{}), 'layer_boundaries_mm':boundaries.tolist(),
        'fraction_split':'uniform within each original layer; proportional to thickness'}
    return validate_daycent_soil(result)


def read_daycent_soil(path):
    df = pd.read_csv(path, sep=r'\s+', header=None)
    if len(df.columns) != len(SOIL_COLUMNS):
        raise ValueError('DayCent soils.in must have 13 columns')
    df.columns = SOIL_COLUMNS
    df.top_mm *= 10
    df.bottom_mm *= 10
    df.attrs['provenance'] = {'source_file': str(Path(path).resolve()), 'sha256': digest(path)}
    return validate_daycent_soil(df)


def _patch(path, field, value, slash=False):
    pattern = re.compile(r'^(\s*)[+-]?[\d.]+(?:[EeDd][+-]?\d+)?(\s+' + (r'/\s*' if slash else '') + re.escape(field) + r'(?=\s|$).*)$', re.M)
    text, count = pattern.subn(lambda m: m[1] + f'{float(value):.10g}' + m[2], Path(path).read_text(encoding="utf-8"))
    if count != 1 or not np.isfinite(float(value)):
        raise ValueError(f'Expected one finite site parameter {field}, found {count}')
    Path(path).write_text(text, encoding="utf-8")


def update_daycent_site(path, weather, latitude, longitude, values=None, longitude_convention='east_positive'):
    """Update a user-owned site template; preserve all explicit nutrient pools."""
    weather = validate_daycent_weather(weather)
    if not np.isfinite([latitude, longitude]).all() or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError('Invalid site coordinates')
    if longitude_convention not in ('east_positive', 'west_positive'):
        raise ValueError('Specify longitude convention')
    monthly = weather.assign(month=weather.date.dt.month, year=weather.date.dt.year)
    for month in range(1, 13):
        part = monthly[monthly.month == month]
        for field, value in [('TMN2M', part.tmin_c.mean()), ('TMX2M', part.tmax_c.mean()),
                             ('PRECIP', part.groupby('year').rain_mm.sum().mean() / 10)]:
            _patch(path, f'{field}({month})', value)
    for field, value in {'SITLAT': latitude, 'SITLNG': longitude if longitude_convention == 'east_positive' else -longitude, **(values or {})}.items():
        _patch(path, field, value)
    return str(Path(path).resolve())


def stage_daycent_inputs(template_dir, output_dir, weather, soil, site_file, latitude, longitude,
                         weather_file='weather.wth', driver=0, site_values=None,
                         longitude_convention='east_positive'):
    source, destination = Path(template_dir).resolve(), Path(output_dir).resolve()
    if destination == source or destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('Output and template must be separate, non-nested directories')
    if destination.exists():
        raise FileExistsError('Use a new staging directory')
    # Validate before creating a partial bundle.
    weather = validate_daycent_weather(weather, driver)
    soil = validate_daycent_soil(soil)
    inside(source, site_file)
    inside(source, weather_file)
    shutil.copytree(source, destination)
    write_daycent_weather(weather, inside(destination, weather_file), driver)
    write_daycent_soil(soil, inside(destination, 'soils.in'))
    update_daycent_site(inside(destination, site_file), weather, latitude, longitude, site_values, longitude_convention)
    _patch(inside(destination, 'sitepar.in'), 'usexdrvrs', driver, slash=True)
    # Retarget existing native schedules as well as newly built schedules.
    # Blocks with C weather choice reuse the previous block's forcing.
    for schedule in destination.glob('*.sch'):
        lines = schedule.read_text(encoding="utf-8").splitlines()
        if len(lines) < 3:
            continue
        if any(re.match(r'^\s*Year\s+Month\s+Option', line, re.I) for line in lines):
            lines[2] = site_file + ' Site file name'
            for i, line in enumerate(lines):
                if re.search(r'Weather choice', line, re.I) and line.strip().split()[0] in ('Y', 'F', 'R'):
                    if i + 1 >= len(lines): raise ValueError('Missing schedule weather filename')
                    lines[i + 1] = weather_file
            schedule.write_text('\n'.join(lines) + '\n', encoding="utf-8")
    return {'template_dir': str(destination), 'site_file': site_file, 'weather_file': weather_file,
            'driver': driver, 'weather_sha256': digest(inside(destination, weather_file)),
            'soil_sha256': digest(inside(destination, 'soils.in'))}
