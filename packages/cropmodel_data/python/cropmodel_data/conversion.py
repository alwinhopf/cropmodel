"""Convert shared-provider DSSAT files to neutral, validated model inputs.

Weather and soil downloads remain owned by cropmodel_data. APSIM-specific crop
extraction, initial states and management must be supplied by the study.
"""
from pathlib import Path
import hashlib
import re
import pandas as pd
from cropmodel_data.weather_validation import _wth_code_to_date
from .providers import validate_weather, validate_soil
from .writers import write_met


def _provenance(path):
    path = Path(path)
    return {'source_file': str(path.resolve()), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def read_dssat_weather(path):
    """Read core forcing from every shared provider's WTH, including numeric strings."""
    columns = None
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if re.match(r'^\s*@\s*DATE\b', line, re.I):
            columns = line.strip().lstrip('@').split()
        elif columns and re.match(r'^\s*\d{5,7}\b', line):
            fields = line.split()
            # Writers use seven date characters followed by six-column values;
            # negative adjacent values need fixed-width slicing.
            if len(fields) != len(columns) and len(line) >= 7 + 6 * (len(columns)-1):
                fields = [line[:7].strip()] + [line[7+6*i:13+6*i].strip() for i in range(len(columns)-1)]
            if len(fields) != len(columns):
                raise ValueError('Malformed DSSAT weather row')
            row = dict(zip(columns, fields))
            date = _wth_code_to_date(str(row['DATE']))
            rows.append({'date': date, 'tmax_c': row['TMAX'], 'tmin_c': row['TMIN'],
                         'radiation_mj_m2': row['SRAD'], 'rain_mm': row['RAIN']})
    frame = validate_weather(pd.DataFrame(rows))
    frame.attrs['provenance'] = _provenance(path)
    return frame


def weather_to_met(path, destination, latitude, longitude, *, tav=None, amp=None):
    """Stage Daymet, GRIDMET, AgERA5, POWER and all other WTH sources for APSIM."""
    write_met(read_dssat_weather(path), destination, latitude, longitude, tav=tav, amp=amp)
    return Path(destination)


def read_dssat_soil(path, *, soil_id=None):
    """Read a single selected SOL layer profile; do not invent APSIM state values."""
    profiles = {}
    current = None
    columns = None
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith('*') and not line.startswith('**'):
            current = line[1:].split()[0] if line[1:].strip() else None
            columns = None
        elif re.match(r'^@\s+SLB\b', line):
            header = line.lstrip('@').split()
            columns = header if {'SLB','SBDM','SLLL','SDUL','SSAT','SLOC'}.issubset(header) else None
        elif line.startswith('@'):
            columns = None
        elif columns and line.strip() and not line.lstrip().startswith('!'):
            # DSSAT soil layers are six columns wide, with header names preserved.
            fields = [line[i*6:(i+1)*6].strip() for i in range(len(columns))]
            if not fields[0]: continue
            profiles.setdefault(current, []).append(dict(zip(columns, fields)))
    if soil_id is None:
        if len(profiles) != 1: raise ValueError('Select soil_id for a multi-profile SOL file')
        soil_id = next(iter(profiles))
    if soil_id not in profiles: raise ValueError(f'Soil profile not found: {soil_id}')
    layers = pd.DataFrame(profiles[soil_id]).apply(pd.to_numeric, errors='coerce').replace(-99, float('nan'))
    bottom = layers['SLB'] * 10
    frame = validate_soil(pd.DataFrame({'top_mm': [0] + bottom.iloc[:-1].tolist(), 'bottom_mm': bottom,
        'bulk_density_g_cm3': layers['SBDM'], 'll15': layers['SLLL'], 'dul': layers['SDUL'],
        'sat': layers['SSAT'], 'soc_percent': layers['SLOC']}))
    frame.attrs['provenance'] = {**_provenance(path), 'soil_id': soil_id}
    # Retain provider properties needed by other models; missing stays missing.
    for source, destination in [('SLCL', 'clay_percent'), ('SLHW', 'ph'), ('SLNI', 'nitrogen_percent')]:
        if source in layers:
            frame[destination] = layers[source]
    if {'SLCL', 'SLSI'}.issubset(layers):
        frame['sand_percent'] = 100 - layers.SLCL - layers.SLSI
    if 'SSKS' in layers:
        frame['ksat_cm_s'] = layers.SSKS / 3600  # DSSAT cm/hour -> DayCent cm/second.
    return frame
