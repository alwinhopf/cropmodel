"""DayCent parameter records and native ASCII reports (revision-specific inputs)."""
from pathlib import Path
import re
import math
import pandas as pd
from .core import inside
from dataclasses import replace
import shutil
from .process import execute


def parameter_record(text, code):
    lines = text.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines)
              if re.match(r'^\s*' + re.escape(code) + r'\s+', line)]
    if len(starts) != 1:
        raise ValueError(f'Expected one DayCent entry {code}, found {len(starts)}')
    start = starts[0]
    end = next((i for i in range(start + 1, len(lines))
                if re.match(r'^\s*[A-Za-z][A-Za-z0-9_-]*\s+', lines[i])), len(lines))
    return lines, start, end


def patch_parameter(path, field, value, code=None):
    """Replace just the numeric token; preserve comments and record boundaries."""
    if not math.isfinite(float(value)):
        raise ValueError('Nonfinite DayCent parameter')
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    lines, start, end = parameter_record(text, code) if code else (text.splitlines(keepends=True), 0, len(text.splitlines()))
    pattern = re.compile(r'^(\s*)([+-]?[\d.]+(?:[EeDd][+-]?\d+)?)(\s+(?:/\s*)?[\x27\"]?' + re.escape(field) + r'(?:[\x27\"]|\s|$).*)$')
    hits = []
    for i in range(start, end):
        line = lines[i].rstrip('\r\n')
        match = pattern.match(line)
        if match:
            hits.append(i)
            newline = '\n' if lines[i].endswith('\n') else ''
            lines[i] = match[1] + f'{float(value):.10g}' + match[3] + newline
    if len(hits) != 1:
        raise ValueError(f'Expected one parameter {code}/{field}, found {len(hits)}')
    path.write_text(''.join(lines), encoding="utf-8")


def clone_crop(path, source, destination, description):
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if re.search(r'^\s*' + re.escape(destination) + r'\s+', text, re.M):
        raise ValueError('Destination crop already exists')
    lines, start, end = parameter_record(text, source)
    path.write_text(text.rstrip() + '\n' + destination + ' ' + description + '\n' + ''.join(lines[start+1:end]), encoding="utf-8")


def clone_daycent_crop(path, source, destination, description):
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', destination) or any(c in description for c in '\r\n'):
        raise ValueError('Use a simple crop record code and one-line description')
    clone_crop(path, source, destination, description)
    return str(Path(path).resolve())


def read_report(path):
    path = Path(path)
    if path.suffix.lower() == '.lis':
        lines = path.read_text(encoding="utf-8").splitlines()
        header = next((i for i, line in enumerate(lines) if re.match(r'^\s*time\s+', line, re.I)), None)
        if header is None:
            raise ValueError('Missing DayCent list report header')
        from io import StringIO
        frame = pd.read_csv(StringIO('\n'.join(lines[header:])), sep=r'\s+')
    else:
        frame = pd.read_csv(path) if path.suffix.lower() == '.csv' else pd.read_csv(path, sep=r'\s+')
    frame.columns = [str(c).strip().lstrip('#') for c in frame.columns]
    if {'time','dayofyr'}.issubset(frame):
        years = pd.to_numeric(frame.time, errors='raise').astype(int)
        raw_days = pd.to_numeric(frame.dayofyr, errors='raise')
        if not raw_days.eq(raw_days.astype(int)).all() or not raw_days.between(1, 366).all():
            raise ValueError('Invalid DayCent day-of-year')
        days = raw_days.astype(int)
        frame['date'] = pd.to_datetime(years.astype(str)+'-01-01') + pd.to_timedelta(days-1,unit='D')
        if not (frame.date.dt.year.to_numpy() == years.to_numpy()).all():
            raise ValueError('Invalid DayCent day-of-year')
        frame['year'] = years
    elif 'time' in frame:
        frame['year'] = pd.to_numeric(frame.time, errors='raise').astype(int)
    if 'crpval' in frame:
        frame['crpval'] = frame.crpval.astype(str).str.strip("'\"")
    return frame


def validate_options(spec):
    prefixes = []
    for stage in spec.options.get('initialization', []):
        if Path(stage['schedule']).suffix.lower() != '.sch' or not inside(spec.template_dir, stage['schedule']).is_file():
            raise ValueError('Initialization requires existing .sch schedules')
        prefixes.append(stage['output_prefix'])
        if stage.get('outfiles'):
            inside(spec.template_dir, stage['outfiles'])
    prefixes.append(spec.options.get('output_prefix', 'simulation'))
    if len(prefixes) != len(set(prefixes)):
        raise ValueError('Every initialization stage needs a distinct output prefix')
    for prefix in prefixes:
        if not re.fullmatch(r'[A-Za-z0-9_-]+', prefix):
            raise ValueError('DayCent output prefixes must be simple names')
    stages = spec.options.get('initialization', []) + [dict(output_prefix=prefixes[-1], restart=spec.options.get('restart'))]
    produced = set()
    for stage in stages:
        restart = stage.get('restart')
        if restart:
            inside(spec.template_dir, restart + '.bin')
            if restart == stage['output_prefix']:
                raise ValueError('Output must not overwrite its restart state')
            if restart in prefixes and restart not in produced:
                raise ValueError('Restart cannot refer to a future initialization stage')
            if restart not in produced and not inside(spec.template_dir, restart + '.bin').is_file():
                raise ValueError('Restart must exist or come from an earlier stage')
        produced.add(stage['output_prefix'])
    if spec.options.get('list_reports'):
        executable = Path(spec.options.get('list_executable', ''))
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError('Binary extraction requires an absolute DDlist100 executable')
        for report in spec.options['list_reports']:
            if not inside(spec.template_dir, report['variables_file']).is_file():
                raise ValueError('Missing binary report variable list')
            if not re.fullmatch(r'[A-Za-z0-9_-]+', report['output_prefix']):
                raise ValueError('Invalid list report prefix')


EVENTS = {'crop': 'CROP', 'plant': 'PLTM', 'fertilize': 'FERT', 'irrigate': 'IRRI',
          'till': 'CULT', 'harvest': 'HARV', 'last': 'LAST', 'first': 'FRST',
          'organic_amendment': 'OMAD', 'graze': 'GRAZ', 'fire': 'FIRE'}
CODE_EVENTS = {'CROP', 'FERT', 'IRRI', 'CULT', 'HARV', 'OMAD', 'GRAZ', 'FIRE'}


def write_daycent_schedule(header_template, path, start_year, end_year, site_file,
                           weather_file, events, repeat_years=None, weather_choice='Y',
                           output_interval=1.0, output_start_year=None):
    """Build one rotation block using an explicit native header and event codes.

    Event date is a calendar date; alternatively year is a 1-based rotation year
    and day is day-of-year. Code is a record in the relevant .100 file or a
    user-supplied native inline option. Event order on the same day is preserved.
    """
    start_year, end_year = int(start_year), int(end_year)
    repeat = int(repeat_years or (end_year - start_year + 1))
    if end_year < start_year or repeat < 1 or weather_choice not in ('Y', 'F') or not math.isfinite(output_interval) or output_interval <= 0:
        raise ValueError('Invalid DayCent schedule years, weather or interval')
    for name in (site_file, weather_file):
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
            raise ValueError('Schedule files must have simple relative filenames')
    lines = Path(header_template).read_text(encoding="utf-8").splitlines()
    boundary = next((i for i, line in enumerate(lines) if re.match(r'^\s*Year\s+Month\s+Option', line, re.I)), None)
    if boundary is None or boundary < 3:
        raise ValueError('Provide a native DayCent schedule header template')
    header = lines[:boundary + 1]
    header[0] = f'{start_year} Starting year'
    header[1] = f'{end_year} Last year'
    header[2] = f'{site_file} Site file name'
    rows = []
    for index, event in enumerate(events):
        if 'date' in event:
            date = pd.Timestamp(event['date'])
            if pd.isna(date) or not start_year <= date.year <= end_year:
                raise ValueError('Management date is outside the schedule')
            year, day = date.year - start_year + 1, date.day_of_year
            if repeat < end_year - start_year + 1:
                raise ValueError('Use rotation year/day events for repeating blocks')
        else:
            year, day = int(event['year']), int(event['day'])
        if not 1 <= year <= repeat or not 1 <= day <= 366:
            raise ValueError('Invalid management rotation year/day')
        if day == 366:
            import calendar
            if any(not calendar.isleap(y) for y in range(start_year + year - 1, end_year + 1, repeat)):
                raise ValueError('Day 366 management occurs in a non-leap year')
        native = EVENTS.get(event['operation'], str(event['operation']).upper())
        if native not in set(EVENTS.values()):
            raise ValueError('Unknown DayCent management operation')
        code = str(event.get('code', '')).strip()
        if (native in CODE_EVENTS and not code) or (native not in CODE_EVENTS and code) or any(c in code for c in '\n\r#'):
            raise ValueError('A valid native event code is required')
        rows.append((year, day, index, f'{year:4d} {day:4d} {native}' + (' ' + code if code else '')))
    block = ['1 Block #', f'{end_year} Last year', f'{repeat} Repeats # years',
             f'{output_start_year if output_start_year is not None else start_year} Output starting year',
             '12 Output month', f'{output_interval:.10g} Output interval', f'{weather_choice} Weather choice', weather_file]
    Path(path).write_text('\n'.join(header + block + [r[3] for r in sorted(rows)] + ['-999 -999 X']) + '\n', encoding="utf-8")
    return str(Path(path).resolve())


def daycent_mapping(variable, table, column, source_unit, kind, *, carbon_fraction=None,
                    cycle_column='year', date_column=None, soc_depth_cm=None, **kwargs):
    """Explicit conversions for neutral yields, stocks and gas fluxes."""
    conversions = {('soil_organic_carbon', 'g C/m2'): ('kg C/ha', 10),
                   ('biomass_carbon', 'g C/m2'): ('kg C/ha', 10),
                   ('n2o_n', 'g N/m2'): ('kg N/ha', 10),
                   ('n2o', 'g N/m2'): ('kg N2O/ha', 10 * 44 / 28),
                   ('n2o_n', 'g N/ha'): ('kg N/ha', .001),
                   ('n2o', 'g N/ha'): ('kg N2O/ha', .001 * 44 / 28),
                   ('water', 'cm'): ('mm', 10)}
    if variable in ('yield', 'biomass') and source_unit == 'g C/m2':
        if carbon_fraction is None or not math.isfinite(carbon_fraction) or not 0 < carbon_fraction <= 1:
            raise ValueError('Dry matter conversion requires an explicit carbon fraction')
        unit, scale = 'kg dry matter/ha', 10 / carbon_fraction
    elif (variable, source_unit) in conversions:
        unit, scale = conversions[(variable, source_unit)]
    else:
        raise ValueError('Unsupported conversion; declare a custom explicit mapping')
    if variable == 'soil_organic_carbon' and (soc_depth_cm is None or not math.isfinite(soc_depth_cm) or soc_depth_cm <= 0):
        raise ValueError('SOC stock requires an explicit depth basis')
    mapping = dict(kind=kind, variable=variable, table=table, column=column, unit=unit,
                   scale=scale, cycle_column=cycle_column, source_unit=source_unit,
                   carbon_fraction=carbon_fraction, soc_depth_cm=soc_depth_cm, **kwargs)
    if date_column:
        mapping['date_column'] = date_column
    return mapping


class DayCentAdapter:
    """Runs a staged schedule and reads explicitly mapped native reports.

    Model version, weather driver, soil and initialization are caller evidence.
    No crop, restart state, output units or calendar is inferred from filenames.
    """
    def prepare(self, spec, work):
        if Path(spec.entrypoint).suffix.lower() != '.sch':
            raise ValueError('DayCent entrypoint must be .sch')
        for mapping in spec.mappings:
            p = inside(work, mapping['table'])
            if p.is_file():
                p.unlink()
        for name in (spec.options.get('output_prefix', 'simulation') + '.bin',):
            p = inside(work, name)
            if p.is_file():
                p.unlink()
        for stage in spec.options.get('initialization', []):
            p = inside(work, stage['output_prefix'] + '.bin')
            if p.is_file():
                p.unlink()
        soil_updates = {}
        for parameter in spec.parameters:
            if parameter['name'] in spec.theta:
                target = parameter['target']
                path = inside(work, target['file'])
                if 'layer' in target:
                    from cropmodel_data import read_daycent_soil
                    if path not in soil_updates: soil_updates[path] = read_daycent_soil(path)
                    profile = soil_updates[path]
                    layer = target['layer']
                    if not isinstance(layer, int) or not 1 <= layer <= len(profile) or target['field'] not in profile.columns:
                        raise ValueError('Soil targets require a 1-based layer and native soil property name')
                    profile.loc[profile.index[layer-1], target['field']] = spec.theta[parameter['name']]
                else:
                    patch_parameter(path, target['field'], spec.theta[parameter['name']], target.get('code'))
        for path, profile in soil_updates.items():
            from cropmodel_data import write_daycent_soil
            write_daycent_soil(profile, path)

    def execute(self, spec, work, lock_stream=None):
        stages = list(spec.options.get('initialization', []))
        stages.append(dict(schedule=spec.entrypoint,
                           output_prefix=spec.options.get('output_prefix', 'simulation'),
                           restart=spec.options.get('restart'), outfiles=spec.options.get('outfiles')))
        for i, stage in enumerate(stages):
            if stage.get('outfiles'):
                shutil.copyfile(inside(work, stage['outfiles']), work / 'outfiles.in')
            # Intermediate output must never be mistaken for experiment output.
            if i == len(stages) - 1:
                for mapping in spec.mappings:
                    table = inside(work, mapping['table'])
                    if table.is_file(): table.unlink()
            configured = replace(spec, entrypoint=stage['schedule'], options={**spec.options,
                                 'output_prefix': stage['output_prefix'], 'restart': stage.get('restart')})
            execute(self.command(configured, work), work, spec.timeout, lock_stream=lock_stream)
            log = (work / 'execution.log').read_text(errors='replace', encoding="utf-8")
            shutil.copyfile(work / 'execution.log', work / f"stage-{i}-{stage['output_prefix']}.log")
            if 'Execution success.' not in log or not inside(work, stage['output_prefix'] + '.bin').is_file():
                raise RuntimeError(f"DayCent stage {stage['output_prefix']} failed native completion")
        for report in spec.options.get('list_reports', []):
            output = inside(work, report['output_prefix'] + '.lis')
            if output.is_file(): output.unlink()
            # The subprocess helper uses execution.log; retain the model success log.
            shutil.copyfile(work / 'execution.log', work / 'model-execution.log')
            try:
                execute([spec.options['list_executable'], spec.options.get('output_prefix', 'simulation'),
                         report['output_prefix'], report['variables_file']], work, spec.timeout, lock_stream=lock_stream)
                shutil.copyfile(work / 'execution.log', work / (report['output_prefix'] + '-list.log'))
                if not output.is_file(): raise RuntimeError('DDlist100 produced no list report')
            finally:
                shutil.copyfile(work / 'model-execution.log', work / 'execution.log')

    def command(self, spec, work):
        prefix = spec.options.get('output_prefix', 'simulation')
        inside(work, prefix + '.bin')
        command = spec.command + ['-s', str(Path(spec.entrypoint).with_suffix('')), '-N', prefix]
        if spec.options.get('restart'):
            restart = spec.options['restart']
            inside(work, restart + '.bin')
            if not inside(work, restart + '.bin').is_file():
                raise FileNotFoundError('Missing staged binary restart')
            command += ['-e', restart]
        return command + list(spec.options.get('args', []))

    def collect(self, spec, work):
        from .adapters import _records
        if 'Execution success.' not in (work / 'execution.log').read_text(errors='replace', encoding="utf-8"):
            raise RuntimeError('DayCent did not report Execution success; inspect execution.log')
        prefix = spec.options.get('output_prefix', 'simulation')
        if not inside(work, prefix + '.bin').is_file():
            raise RuntimeError('DayCent produced no binary state')
        tables = {m['table']: read_report(inside(work, m['table'])) for m in spec.mappings}
        for mapping in spec.mappings:
            frame = tables[mapping['table']]
            if mapping.get('derived'):
                derived = mapping['derived']
                numerator = pd.to_numeric(frame[derived['numerator']], errors='coerce')
                denominator = pd.to_numeric(frame[derived['denominator']], errors='coerce')
                frame[mapping['column']] = numerator / denominator.where(denominator.ne(0))
        return _records(spec, tables)
