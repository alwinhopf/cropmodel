from pathlib import Path
import json
import numpy as np
import pandas as pd
from .providers import validate_weather, validate_soil
from .weather_format import format_wth_value


def _climate(df):
    mean = (df.tmax_c + df.tmin_c) / 2
    months = mean.groupby(pd.to_datetime(df.date).dt.month).mean()
    if len(months) != 12:
        raise ValueError('Supply tav/amp explicitly for less than a full annual cycle')
    return float(mean.mean()), float(months.max() - months.min())


def _metadata(path, df):
    Path(str(path) + '.provenance.json').write_text(json.dumps(df.attrs.get('provenance', {}), indent=2, allow_nan=False), encoding='utf-8')


def write_met(df, path, latitude, longitude, *, tav=None, amp=None):
    df = validate_weather(df)
    if tav is None or amp is None:
        tav, amp = _climate(df)
    lines = ['[weather.met.weather]', f'latitude = {latitude}', f'longitude = {longitude}',
             f'tav = {tav}', f'amp = {amp}', 'year day radn maxt mint rain', '() () (MJ/m2/day) (oC) (oC) (mm)']
    for r in df.itertuples():
        d = pd.Timestamp(r.date)
        lines.append(f'{d.year} {d.day_of_year} {r.radiation_mj_m2:.6f} {r.tmax_c:.6f} {r.tmin_c:.6f} {r.rain_mm:.6f}')
    Path(path).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    _metadata(path, df)


def write_wth(df, path, latitude, longitude, *, station='CM01', elevation=-99, tav=None, amp=None):
    df = validate_weather(df)
    if len(station) != 4 or not station.isascii() or not station.isalnum():
        raise ValueError('DSSAT station must be four ASCII alphanumeric characters')
    if tav is None or amp is None:
        tav, amp = _climate(df)
    lines = ['$WEATHER DATA : neutral cropmodel_data', '@ INSI      LAT     LONG  ELEV   TAV   AMP REFHT WNDHT',
             f'  {station:4} {latitude:8.3f} {longitude:8.3f}{elevation:6.0f}{tav:6.1f}{amp:6.1f}{-99:6.1f}{-99:6.1f}',
             '@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND']
    for r in df.itertuples():
        d = pd.Timestamp(r.date)
        values = [r.radiation_mj_m2, r.tmax_c, r.tmin_c, r.rain_mm, -99, -99, -99]
        fields = [format_wth_value(v) for v in values]
        if any(len(f) != 6 for f in fields):
            raise ValueError('Weather value exceeds DSSAT field width')
        lines.append(f'{d.year:04d}{d.day_of_year:03d}' + ''.join(fields))
    Path(path).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    _metadata(path, df)


def apsim_physical(df):
    df = validate_soil(df)
    return {'Thickness': (df.bottom_mm - df.top_mm).tolist(), 'BD': df.bulk_density_g_cm3.tolist(),
            'LL15': df.ll15.tolist(), 'DUL': df.dul.tolist(), 'SAT': df.sat.tolist()}


def dssat_soil_layers(df):
    df = validate_soil(df)
    return pd.DataFrame({'SLB': df.bottom_mm / 10, 'SBDM': df.bulk_density_g_cm3,
                         'SLLL': df.ll15, 'SDUL': df.dul, 'SSAT': df.sat, 'SLOC': df.soc_percent})
