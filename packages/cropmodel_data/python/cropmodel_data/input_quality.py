"""Read-only physical QA and explicit, conservative local input repair.

DSSAT stores clay and silt; sand is the remainder, NOT organic carbon or stones.
Bounds are broad acceptance limits, not agronomic calibration targets.
"""
from pathlib import Path
import hashlib
import json
import math
import os
import re
import tempfile
from datetime import timedelta

POLICY = 'physical-inputs-v2'
MAX_RAIN_MM = 1000.0
# Room for particle densities other than 2.65 g/cm3 and for rounding.
PORE_SPACE_TOLERANCE = 0.05  # VERIFY: volume fraction above 1 - SBDM/2.65
WEATHER = {'SRAD': (0, 60), 'TMAX': (-90, 60), 'TMIN': (-90, 60),
           'RAIN': (0, MAX_RAIN_MM), 'TDEW': (-100, 60), 'RH2M': (0, 100), 'WIND': (0, 8640)}
SOIL = {'SBDM': (0, 2.65), 'SLOC': (0, 100), 'SLCL': (0, 100),
        'SLSI': (0, 100), 'SLCF': (0, 100), 'SLNI': (0, 100),
        'SLHW': (0, 14), 'SLHB': (0, 14), 'SCEC': (0, 1000),
        'SSKS': (0, 10000), 'SRGF': (0, 1)}

def _hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def _bad(value, bounds, positive=False):
    return not math.isfinite(value) or value < bounds[0] or value > bounds[1] or (positive and value == 0)

def _layers(path):
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    fields = None
    profile = ''
    for i, line in enumerate(lines):
        if line.startswith('*'):
            profile = line.split()[0][1:]
            fields = None
        if line.startswith('@'):
            fields = list(re.finditer(r'\S+', line))[1:] if re.match(r'^@\s+SLB\b', line) else None
        elif fields and line.strip() and not line.lstrip().startswith('!'):
            ends = [f.end() for f in fields]
            spans = dict(zip([f.group() for f in fields], zip([0]+[e+1 for e in ends[:-1]], ends)))
            values = {name: float(line[a:b]) for name, (a,b) in spans.items() if name != 'SLMH'}
            yield i, profile, values, spans

def audit_input_quality(path, kind):
    """Return JSON-compatible findings without writing or repairing anything.

    Findings of severity 'warning' do not make a file invalid.
    """
    path = Path(path)
    issues = []
    def add(field, location, value, reason, severity='error'):
        issues.append(dict(field=field, location=str(location), value=str(value), reason=reason, severity=severity))
    try:
        if kind == 'weather':
            from .weather_repair import _parse_wth
            _, _, _, data, status = _parse_wth(path)
            if status != 'ok':
                raise ValueError(status)
            dates = data['_DATE_OBJ'].tolist()
            if any(d is None for d in dates) or any(b-a != timedelta(days=1) for a,b in zip(dates, dates[1:])):
                add('DATE', 'file', '', 'Dates must be valid, unique, ordered and consecutive')
            for _, row in data.iterrows():
                for name, bounds in WEATHER.items():
                    value = float(row[name])
                    if not math.isfinite(value) and name not in ('SRAD','TMAX','TMIN','RAIN'):
                        continue
                    if _bad(value, bounds, name == 'SRAD'):
                        add(name, row['DATE'], value, 'Missing or outside physical acceptance range')
                if row.TMIN > row.TMAX:
                    add('TMIN/TMAX', row['DATE'], '', 'Minimum exceeds maximum temperature')
                if row.TDEW > row.TMAX:
                    add('TDEW', row['DATE'], row.TDEW, 'Dewpoint exceeds daily maximum temperature')
        elif kind == 'soil':
            from .soil_hydraulics import pore_space
            from .soil_validation import soil_file_issue
            structural = soil_file_issue(path)
            if structural:
                add('FORMAT', 'file', '', structural)
                return dict(policy=POLICY, path=str(path), sha256=_hash(path), valid=False, issues=issues)
            for _, profile, row, _ in _layers(path):
                location = f'{profile}:{row["SLB"]:g}cm'
                for name, bounds in SOIL.items():
                    value = row.get(name, -99)
                    if value == -99 and name not in ('SBDM','SLOC','SLCL','SLSI'):
                        continue
                    if _bad(value, bounds, name == 'SBDM'):
                        add(name, location, value, 'Missing or outside physical acceptance range')
                clay, silt = row.get('SLCL', -99), row.get('SLSI', -99)
                if clay >= 0 and silt >= 0 and clay+silt > 100:
                    add('TEXTURE', location, clay+silt, 'Clay + silt exceeds 100%; implied sand is negative')
                pores = pore_space(row.get('SBDM', -99))
                if row['SSAT'] > pores + PORE_SPACE_TOLERANCE:
                    add('SSAT', location, row['SSAT'], f'Saturation exceeds the {pores:.3f} pore space of SBDM {row["SBDM"]:g}', 'warning')
        else:
            raise ValueError('kind must be weather or soil')
    except (ValueError, TypeError, KeyError, OSError) as exc:
        add('FORMAT', 'file', '', str(exc))
    valid = not any(issue['severity'] == 'error' for issue in issues)
    return dict(policy=POLICY, path=str(path), sha256=_hash(path), valid=valid, issues=issues)

def repair_input_quality(path, kind, output_path=None, max_gap_days=3, repair_rain=False,
                         policy=None, in_place=False, dry_run=False):
    """Write a separate repaired candidate and before/after audit, never the source.

    Weather uses bounded calendar-adjacent valid donors; temperature pairs are
    swapped only in runs of at most ``max_gap_days`` days. Soil permits only tiny
    texture rounding excess (<=0.2 percentage points); larger errors need source
    recovery. No clipping of extreme observations or invented soil properties.
    Remaining errors are returned explicitly; candidate is not approved for use.
    """
    if policy is not None:
        from .deterministic_repair import repair
        return repair(path, kind, output_path, policy, in_place=in_place, dry_run=dry_run)
    if in_place or dry_run or output_path is None:
        raise ValueError('Explicit deterministic policy required for in-place/dry-run repair')
    from .weather_repair import _parse_wth, _write_wth, _missing_runs
    import numpy as np
    source, target = Path(path), Path(output_path)
    if source.resolve() == target.resolve() or target.exists():
        raise ValueError('Use a new output path; original inputs are preserved')
    if max_gap_days < 1:
        raise ValueError('max_gap_days must be positive')
    before = audit_input_quality(source, kind)
    changes = []
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=source.suffix)
    os.close(fd)
    try:
        Path(tmp).write_bytes(source.read_bytes())
        if kind == 'weather':
            lines, header, _, data, status = _parse_wth(source)
            if status != 'ok':
                raise ValueError(status)
            dates = data['_DATE_OBJ'].tolist()
            if any(d is None for d in dates) or any(b-a != timedelta(days=1) for a,b in zip(dates, dates[1:])):
                raise ValueError('Repair date coverage separately before value repair')
            # A longer run points to a systematic error, such as exchanged columns.
            for start, end, length in _missing_runs((data.TMIN > data.TMAX).to_numpy()):
                for i, row in data.loc[start:end].iterrows() if length <= max_gap_days else ():
                    if row.TMIN-row.TMAX <= 2 and not _bad(row.TMIN, WEATHER['TMIN']) and not _bad(row.TMAX, WEATHER['TMAX']):
                        data.loc[i, ['TMAX','TMIN']] = [row.TMIN,row.TMAX]
                        changes.append(dict(field='TMAX/TMIN',location=str(row.DATE),old=[row.TMAX,row.TMIN],new=[row.TMIN,row.TMAX],method='swap_inversion_le_2C'))
            for name, bounds in WEATHER.items():
                if name == 'RAIN' and not repair_rain:
                    continue
                values = data[name].to_numpy(float).copy()
                bad = np.array([_bad(v, bounds, name == 'SRAD') for v in values])
                if name == 'TDEW':
                    bad |= values > data.TMAX.to_numpy(float)
                for start,end,length in _missing_runs(bad):
                    if length <= max_gap_days and start > 0 and end+1 < len(values) and not bad[start-1] and not bad[end+1]:
                        fill = float((values[start-1]+values[end+1])/2)
                        for i in range(start,end+1):
                            changes.append(dict(field=name, location=str(data.loc[i,'DATE']), old=str(values[i]), new=fill, method='adjacent_valid_mean'))
                        data.loc[start:end,name] = fill
            _write_wth(tmp, lines, header, data)
        elif kind == 'soil':
            lines = source.read_text(encoding='utf-8').splitlines()
            for i, profile, row, spans in _layers(source):
                total = row.get('SLCL', -99)+row.get('SLSI', -99)
                if row.get('SLCL', -99) >= 0 and row.get('SLSI', -99) >= 0 and 100 < total <= 100.2:
                    name = 'SLSI' if row['SLSI'] >= row['SLCL'] else 'SLCL'
                    value = round(row[name]-(total-100),1)
                    a,b = spans[name]
                    lines[i] = lines[i][:a]+f'{value:.1f}'.rjust(b-a)+lines[i][b:]
                    changes.append(dict(field=name,location=f'{profile}:{row["SLB"]}',old=row[name],new=value,method='texture_rounding_excess'))
            Path(tmp).write_text('\n'.join(lines)+'\n',encoding='utf-8')
        else:
            raise ValueError('kind must be weather or soil')
        after = audit_input_quality(tmp,kind)
        os.replace(tmp,target)
        after['path'] = str(target)
        result = dict(before=before, after=after, changes=changes)
        target.with_suffix(target.suffix+'.quality.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
        return result
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink()

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Local physical QA; repair is explicit and writes new candidates.')
    parser.add_argument('path', type=Path)
    parser.add_argument('--kind', choices=['soil','weather'], required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--repair', action='store_true')
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--repair-rain', action='store_true')
    args = parser.parse_args()
    if args.repair and args.output_dir is None:
        parser.error('--repair requires --output-dir')
    suffix = '.WTH' if args.kind == 'weather' else '.SOL'
    paths = sorted(args.path.glob('*'+suffix)) if args.path.is_dir() else [args.path]
    if not paths:
        parser.error('No input files found')
    results = [repair_input_quality(p,args.kind,args.output_dir/p.name,repair_rain=args.repair_rain)
               if args.repair else audit_input_quality(p,args.kind) for p in paths]
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(results,indent=2),encoding='utf-8')
    raise SystemExit(0 if all((r['after'] if args.repair else r)['valid'] for r in results) else 2)
