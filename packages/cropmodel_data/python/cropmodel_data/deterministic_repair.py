"""Explicit offline model-compatibility policies; no provider or network calls."""
from pathlib import Path
import hashlib
import json
import math
import os
import tempfile


def _estimated_limits(record, depth):
    """Limits of one layer that its hydraulics record calls estimated, and the record."""
    while isinstance(record, dict) and 'original_hydraulic_provenance' in record:
        record = record['original_hydraulic_provenance']
    for layer in (record or {}).get('layers', []):
        if layer.get('depth_bottom_cm') == depth:
            methods = layer.get('methods') or {
                k: layer[k].get('method') for k in ('SDUL', 'SSAT') if isinstance(layer.get(k), dict)}
            return {k for k, v in methods.items() if str(v).startswith('saxton_rawls')}, layer
    return set(), {}


def _limit_to_pore_space(row, record, change):
    """Apply the density limit of soil_hydraulics.density_limited to a written layer."""
    from .soil_hydraulics import pore_space, saxton_conductivity
    estimated, layer = _estimated_limits(record, row['SLB'])
    fragments = layer.get('SSAT', {}).get('coarse_fragments_pct') or 0
    pores = pore_space(row.get('SBDM', -99)) * (1 - fragments/100)
    if 'SSAT' not in estimated or not row['SSAT'] > pores + .001:
        return
    before = row['SSAT'], row['SDUL'], row['SLLL']
    if 'SDUL' in estimated:
        change('SDUL', max(row['SDUL'] - .2*(row['SSAT']-pores), row['SLLL'] + .04), 3, 'density_adjusted_field_capacity')
    change('SSAT', min(row['SSAT'], max(pores, row['SDUL'] + .04)), 3, 'saturation_limited_to_pore_space')
    # Conductivity follows saturation where the same equation produced it.
    ks = row.get('SSKS', -99)
    if layer.get('dul_kpa', 33) == 33 and ks > 0:
        if abs(saxton_conductivity(*before, fragments/100) - ks) <= max(.02, .03*ks):
            change('SSKS', saxton_conductivity(row['SSAT'], row['SDUL'], row['SLLL'], fragments/100), 2,
                   'conductivity_for_limited_saturation')


def repair(path, kind, output_path, policy, in_place=False, dry_run=False):
    from .input_quality import audit_input_quality, _layers
    source = Path(path)
    if not in_place and output_path is None:
        raise ValueError('output_path is required unless in_place=True')
    target = source if in_place else Path(output_path)
    if not in_place and (target.resolve() == source.resolve() or target.exists()):
        raise ValueError('Use a new output path or explicit in_place=True')
    allowed = {'zero_temperature_pair', 'radiation_floor', 'dewpoint_cap',
               'interpolate_single_missing', 'daymet_calendar', 'temperature_statistics',
               'truncate_bedrock', 'normalize_texture', 'saturation_gap',
               'bulk_density_floor', 'site_spacing', 'compact_slmh', 'pore_space'}
    if not isinstance(policy, dict) or set(policy) - allowed:
        raise ValueError('Unknown deterministic repair policy option')
    if any(not isinstance(v, bool) for v in policy.values()):
        raise ValueError('Policy options must be booleans')
    original = source.read_bytes()
    prior_sidecar = Path(str(source)+'.hydraulics.json')
    prior_hydraulics = json.loads(prior_sidecar.read_text(encoding="utf-8")) if kind=='soil' and prior_sidecar.exists() else None
    digest = hashlib.sha256(original).hexdigest()
    lines = original.decode('utf-8').splitlines()
    changes = []
    def record(field, location, old, new, method):
        changes.append(dict(field=field, location=str(location), old=old, new=new, method=method))
    if kind == 'weather':
        import numpy as np
        import pandas as pd
        from .weather_repair import _parse_wth, _write_wth
        lines, header, _, data, status = _parse_wth(source)
        if status != 'ok':
            raise ValueError(status)
        dates = pd.to_datetime(data['_DATE_OBJ'])
        if dates.isna().any() or dates.duplicated().any() or not dates.is_monotonic_increasing:
            raise ValueError('Invalid, duplicate or unordered dates')
        if policy.get('daymet_calendar'):
            import calendar
            extra = []
            for year in sorted(set(dates.dt.year)):
                expected = pd.Timestamp(year, 12, 31)
                if calendar.isleap(year) and expected not in set(dates):
                    donor = data[dates == pd.Timestamp(year, 12, 30)]
                    if len(donor) != 1:
                        raise ValueError('Daymet leap-day donor unavailable')
                    row = donor.iloc[0].copy()
                    row['DATE'] = f'{year}366'
                    row['_DATE_OBJ'] = expected.date()
                    extra.append(row)
                    record('DATE', row['DATE'], None, 'duplicate December 30', 'daymet_365_to_366')
            if extra:
                data = pd.concat([data, pd.DataFrame(extra)], ignore_index=True).sort_values('_DATE_OBJ').reset_index(drop=True)
                dates = pd.to_datetime(data['_DATE_OBJ'])
        if (dates.diff().dropna() != pd.Timedelta(days=1)).any():
            raise ValueError('Unresolved calendar gaps')
        def set_values(name, mask, values, method):
            idx = data.index[mask]
            for i, value in zip(idx, np.broadcast_to(values, (len(idx),))):
                old = float(data.at[i, name])
                record(name, data.at[i, 'DATE'], old if math.isfinite(old) else None, float(value), method)
                data.at[i, name] = value
        if policy.get('interpolate_single_missing'):
            for name in ('SRAD','TMAX','TMIN','RAIN','TDEW','RH2M','WIND'):
                from .input_quality import WEATHER
                v = data[name].to_numpy(float)
                valid = np.isfinite(v) & (v != -99) & (v >= WEATHER[name][0]) & (v <= WEATHER[name][1])
                missing = ~np.isfinite(v) | (v == -99)
                idx = np.where(missing[1:-1] & valid[:-2] & valid[2:])[0] + 1
                mask = np.zeros(len(v), dtype=bool); mask[idx] = True
                set_values(name, mask, (v[idx-1]+v[idx+1])/2, 'linear_single_missing_day')
        if policy.get('zero_temperature_pair'):
            mask = (data.TMAX == 0) & (data.TMIN == 0)
            set_values('TMAX', mask, .1, 'explicit_zero_pair_guard')
        if policy.get('radiation_floor'):
            # Missing and negative values are errors, not observations to clamp.
            mask = (data.SRAD >= 0) & (data.SRAD < .1)
            set_values('SRAD', mask, .1, 'explicit_radiation_floor')
        if policy.get('dewpoint_cap'):
            mask = np.isfinite(data.TDEW) & np.isfinite(data.TMAX) & (data.TDEW != -99) & (data.TMAX != -99) & (data.TDEW > data.TMAX)
            set_values('TDEW', mask, data.loc[mask, 'TMAX'].to_numpy(), 'explicit_dewpoint_cap')
        if policy.get('temperature_statistics'):
            if not np.isfinite(data[['TMAX','TMIN']].to_numpy()).all() or (data[['TMAX','TMIN']] == -99).any().any():
                raise ValueError('Cannot compute TAV/AMP with missing temperatures')
            mean = (data.TMAX + data.TMIN)/2
            monthly = pd.DataFrame({'t':mean, 'year':dates.dt.year, 'month':dates.dt.month}).groupby(['year','month']).t.mean()
            if any(monthly.groupby(level=0).size() != 12):
                raise ValueError('TAV/AMP requires complete annual month coverage')
            values = {'TAV': float(mean.mean()), 'AMP': float(monthly.groupby(level=0).agg(lambda x: x.max()-x.min()).mean())}
            import re
            found = False
            for i, line in enumerate(lines[:header]):
                if line.startswith('@') and 'TAV' in line and 'AMP' in line:
                    found = True
                    for token in re.finditer(r'\S+', line):
                        if token.group() in values:
                            end = token.end(); start = end-5
                            value = values[token.group()]
                            text = f'{value:5.1f}'
                            if len(text) != 5: raise ValueError('Temperature statistic field overflow')
                            old = lines[i+1][start:end]
                            if old != text:
                                record(token.group(), 'header', old, text, 'daily_mean_annual_monthly_amplitude')
                                lines[i+1] = lines[i+1][:start]+text+lines[i+1][end:]
            if not found: raise ValueError('Missing TAV/AMP header')
    elif kind == 'soil':
        import re as _re
        removed = set(); truncated = set(); retained = {}; last_bd = {}
        by_profile = {}
        for item in _layers(source):
            by_profile.setdefault(item[1], []).append(item)
        def _missing_hyd(r):
            h = [r.get(k, -99) for k in ('SLLL', 'SDUL', 'SSAT')]
            return any((not math.isfinite(v)) or v <= 0 or v > 1 for v in h)
        def _valid_hyd(r):
            h = [r.get(k, -99) for k in ('SLLL', 'SDUL', 'SSAT')]
            return all(math.isfinite(v) and 0 < v <= 1 for v in h) and h[0] < h[1] <= h[2]
        def _is_rock(r):
            return r.get('SLCF', -99) >= 90 or _missing_hyd(r)
        compact_slmh = policy.get('compact_slmh', bool(policy.get('truncate_bedrock') or policy.get('site_spacing')))
        for profile, p_layers in by_profile.items():
            cut_idx = len(p_layers)
            if policy.get('truncate_bedrock'):
                while cut_idx > 0 and _is_rock(p_layers[cut_idx - 1][2]):
                    cut_idx -= 1
                if cut_idx == 0:
                    raise ValueError('Truncation would remove an entire profile')
                for idx in range(cut_idx, len(p_layers)):
                    li, _, lrow, _ = p_layers[idx]
                    truncated.add(profile); removed.add(li)
                    record('LAYER', f'{profile}:{lrow["SLB"]}', lines[li], None, 'explicit_bedrock_truncation')
                if cut_idx < len(p_layers):
                    new_depth = int(round(p_layers[cut_idx - 1][2]['SLB']))
                    orig_depth = int(round(p_layers[-1][2]['SLB']))
                    for hi in range(p_layers[0][0] - 1, -1, -1):
                        toks = lines[hi].split()
                        if toks and toks[0] == f'*{profile}':
                            m = _re.match(r'^(\*\S+\s+\S+\s+\S+)(\s+\d+)(\s.*|$)', lines[hi])
                            if m and int(m.group(2)) == orig_depth and orig_depth != new_depth:
                                w = len(m.group(2))
                                record('DEPTH', profile, orig_depth, new_depth, 'truncate_profile_header_depth')
                                lines[hi] = m.group(1) + f'{new_depth:>{w}d}' + m.group(3)
                            break
            for i, _, row, spans in p_layers[:cut_idx]:
                def change(name, value, digits, method):
                    a, b = spans[name]
                    token = f'{value:.{digits}f}'.rjust(b - a)
                    if len(token) > b - a and token.startswith('0.'):
                        token = token[1:]
                    token = token.rjust(b - a)
                    if len(token) > b - a:
                        raise ValueError('Soil field overflow')
                    if float(token) != row[name]:
                        record(name, f'{profile}:{row["SLB"]}', row[name], float(token), method)
                        lines[i] = lines[i][:a] + token + lines[i][b:]
                        row[name] = float(token)
                if policy.get('truncate_bedrock') and row.get('SLCF', -99) >= 90 and _valid_hyd(row):
                    change('SLCF', 0, 0, 'non_bedrock_surface_slcf_reset')
                    if 'SRGF' in spans and 0 <= row.get('SRGF', -99) <= 0.05:
                        change('SRGF', 1.0, 2, 'non_bedrock_surface_srgf_reset')
                if policy.get('truncate_bedrock') and _missing_hyd(row):
                    truncated.add(profile); removed.add(i)
                    record('LAYER', f'{profile}:{row["SLB"]}', lines[i], None, 'explicit_bedrock_truncation')
                    continue
                retained[profile] = retained.get(profile, 0) + 1
                if compact_slmh and 'SLMH' in spans:
                    a, b = spans['SLMH']
                    raw_slmh = lines[i][a:b].strip()
                    if any(ch.isspace() for ch in raw_slmh):
                        compact = _re.sub(r'\s+', '', raw_slmh)[:b - a] or '-99'
                        new_slmh = compact.rjust(b - a)
                        record('SLMH', f'{profile}:{row["SLB"]}', raw_slmh, compact, 'compact_slmh_whitespace')
                        lines[i] = lines[i][:a] + new_slmh + lines[i][b:]
                if policy.get('normalize_texture'):
                    if 'SLCL' in spans and -99 < row.get('SLCL', -99):
                        if row['SLCL'] < 0:
                            change('SLCL', 0.0, 1, 'nonnegative_texture_clamp')
                        elif row['SLCL'] > 100:
                            change('SLCL', 100.0, 1, 'max_texture_clamp')
                    if 'SLSI' in spans and -99 < row.get('SLSI', -99):
                        if row['SLSI'] < 0:
                            change('SLSI', 0.0, 1, 'nonnegative_texture_clamp')
                        elif row['SLSI'] > 100:
                            change('SLSI', 100.0, 1, 'max_texture_clamp')
                    if row.get('SLCL', -99) >= 0 and row.get('SLSI', -99) >= 0:
                        total = row['SLCL'] + row['SLSI']
                        if total > 100:
                            clay = round(100 * row['SLCL'] / total, 1)
                            change('SLCL', clay, 1, 'proportional_texture_normalization')
                            change('SLSI', round(100 - clay, 1), 1, 'proportional_texture_normalization')
                measured_density = row.get('SBDM', -99) > 0
                hydraulic = [row.get(k, -99) for k in ('SLLL', 'SDUL', 'SSAT')]
                if policy.get('saturation_gap') and all(math.isfinite(v) and 0 < v <= 1 for v in hydraulic):
                    if row['SSAT'] < row['SDUL'] + .02:
                        if row['SDUL'] + .02 <= 1:
                            change('SSAT', row['SDUL'] + .02, 3, 'explicit_saturation_gap_0.02')
                        elif row['SSAT'] >= 0.08:
                            capped_dul = round(min(row['SSAT'], 1.0) - .02, 3)
                            change('SDUL', capped_dul, 3, 'cap_sdul_below_physical_ssat')
                            if row['SLLL'] >= row['SDUL']:
                                change('SLLL', max(0.02, round(row['SDUL'] - .04, 3)), 3, 'cap_slll_below_capped_sdul')
                        else:
                            raise ValueError('Requested saturation gap exceeds physical maximum')
                if policy.get('bulk_density_floor'):
                    sloc = row.get('SLOC', -99)
                    floor = .8 if sloc < 5 else .4
                    sbdm = row.get('SBDM', -99)
                    if sbdm <= 0:
                        fill_bd = max(last_bd.get(profile, 1.4), floor)
                        change('SBDM', fill_bd, 2, 'missing_bulk_density_fill')
                    elif sbdm < floor:
                        change('SBDM', floor, 2, 'explicit_model_density_floor')
                    if row.get('SBDM', -99) > 0:
                        last_bd[profile] = row['SBDM']
                if policy.get('pore_space') and measured_density and _valid_hyd(row):
                    _limit_to_pore_space(row, prior_hydraulics, change)
        if truncated - set(retained):
            raise ValueError('Truncation would remove an entire profile')
        if policy.get('site_spacing'):
            def _site_aligned(line_text, lat_val, lon_val):
                if len(line_text) < 42 or line_text[24] != ' ' or line_text[33] != ' ':
                    return False
                if not (line_text[32].isdigit() and line_text[41].isdigit()):
                    return False
                if len(line_text) > 42 and line_text[42] != ' ':
                    return False
                try:
                    return (
                        abs(float(line_text[25:33]) - float(lat_val)) <= 1e-3
                        and abs(float(line_text[34:42]) - float(lon_val)) <= 1e-3
                    )
                except ValueError:
                    return False
            for i, line in enumerate(lines):
                if line.startswith('@SITE'):
                    tokens = lines[i + 1].split()
                    if len(tokens) < 4:
                        raise ValueError('Unrecognized SITE line')
                    sid, country, lat, lon = tokens[:4]
                    if len(sid) > 11 or len(country) > 11:
                        raise ValueError('SITE field overflow')
                    if _site_aligned(lines[i + 1], lat, lon):
                        continue
                    tail = ' '.join(tokens[4:])
                    new = f' {sid:<11s} {country:<11s} {float(lat):8.3f} {float(lon):8.3f}' + (' ' + tail if tail else ' ')
                    if new.rstrip() != lines[i + 1].rstrip():
                        record('SITE', sid, lines[i + 1], new, 'fixed_width_site_alignment')
                        lines[i + 1] = new
        lines = [line for i, line in enumerate(lines) if i not in removed]
    else: raise ValueError('kind must be weather or soil')
    target.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=target.parent,suffix=source.suffix);os.close(fd)
    try:
        if not changes: Path(tmp).write_bytes(original)
        elif kind=='weather':
            # Preserve unaffected observations and precision instead of rewriting every row.
            import re
            from .weather_format import format_wth_value
            from .weather_validation import _parse_wth_data_line
            fields=['SRAD','TMAX','TMIN','RAIN','TDEW','RH2M','WIND']
            edits={}
            for change in changes:
                if change['field'] in fields:
                    edits.setdefault(change['location'],{})[change['field']]=change['new']
            originals={line.split()[0]:line for line in lines[header+1:] if re.match(r'^\s*\d{5,7}\b',line)}
            output=lines[:header+1]
            for code in data.DATE.astype(str):
                row_text=originals.get(code)
                if row_text is None:
                    row_text=originals[code[:4]+'365']
                    row_text=code.rjust(7)+row_text[7:]
                parsed=_parse_wth_data_line(row_text)
                fixed=len(row_text)>=49 and parsed is not None
                if fixed:
                    try:
                        fixed=all(float(row_text[7+6*j:13+6*j]) == parsed[1][j] for j in range(7))
                    except ValueError: fixed=False
                if fixed:
                    for field,value in edits.get(code,{}).items():
                        start=7+6*fields.index(field)
                        token=format_wth_value(value,1)
                        row_text=row_text[:start]+token+row_text[start+6:]
                else:
                    tokens=row_text.split()
                    tokens[0]=code
                    for field,value in edits.get(code,{}).items():tokens[1+fields.index(field)]=str(value)
                    row_text=' '.join(tokens)
                output.append(row_text)
            output.extend(line for line in lines[header+1:] if line.strip() and not re.match(r'^\s*\d{5,7}\b',line))
            Path(tmp).write_text('\n'.join(output)+'\n',encoding='utf-8')
        else: Path(tmp).write_text('\n'.join(lines)+'\n',encoding='utf-8')
        after=audit_input_quality(tmp,kind)
        result=dict(policy='deterministic-model-compatibility-v1',options=policy,source=str(source),source_sha256=digest,after=after,changes=changes,published=False,dry_run=dry_run)
        after['path']=str(target)
        if not dry_run and after['valid']:
            if source.read_bytes()!=original: raise ValueError('Source changed during repair')
            if in_place and changes:
                backup=source.with_name(source.name+'.original-'+digest)
                if backup.exists() and backup.read_bytes()!=original: raise ValueError('Backup collision')
                if not backup.exists():
                    with backup.open('xb') as fh: fh.write(original)
                result['backup']=str(backup)
            if changes:
                pending=target.with_name(target.name+'.repair-'+digest+'.json')
                pending.write_text(json.dumps(result,indent=2,allow_nan=False),encoding='utf-8')
            if changes or not in_place: os.replace(tmp,target)
            if kind=='soil' and changes:
                sidecar=Path(str(source)+'.hydraulics.json')
                prior=prior_hydraulics
                layers=[]
                for _,pid,row,_ in _layers(target):
                    layers.append(dict(profile=pid,depth_bottom_cm=row['SLB'],written_limits={k:row[k] for k in ('SLLL','SDUL','SSAT')}))
                payload=dict(schema=1,source='explicit deterministic repair',sol_sha256=after['sha256'],
                    layers=layers,original_hydraulic_provenance=prior,
                    original_provenance_available=prior is not None,repair_log=str(pending))
                from .input_dataset_repair import _publish
                _publish(Path(str(target)+'.hydraulics.json'),json.dumps(payload,indent=2).encode(),
                    {'method':'preserve_original_and_record_repaired_limits'},False)
            result['published']=True
            if changes:
                # Hash-named logs preserve history and make reruns non-destructive.
                log=target.with_name(target.name+'.repair-'+digest+'.json')
                log.write_text(json.dumps(result,indent=2,allow_nan=False),encoding='utf-8')
        return result
    finally:
        if Path(tmp).exists():Path(tmp).unlink()
