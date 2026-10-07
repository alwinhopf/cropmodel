"""DayCent parameter records and native ASCII reports (revision-specific inputs)."""
from pathlib import Path
import re
import math
import pandas as pd
from .core import inside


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
    text = path.read_text()
    lines, start, end = parameter_record(text, code) if code else (text.splitlines(keepends=True), 0, len(text.splitlines()))
    pattern = re.compile(r'^(\s*)([+-]?[\d.]+(?:[EeDd][+-]?\d+)?)(\s+[\x27\"]?' + re.escape(field) + r'(?:[\x27\"]|\s|$).*)$')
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
    path.write_text(''.join(lines))


def clone_crop(path, source, destination, description):
    path = Path(path)
    text = path.read_text()
    if re.search(r'^\s*' + re.escape(destination) + r'\s+', text, re.M):
        raise ValueError('Destination crop already exists')
    lines, start, end = parameter_record(text, source)
    path.write_text(text.rstrip() + '\n' + destination + ' ' + description + '\n' + ''.join(lines[start+1:end]))


def read_report(path):
    path = Path(path)
    frame = pd.read_csv(path) if path.suffix.lower() == '.csv' else pd.read_csv(path, sep=r'\s+')
    frame.columns = [str(c).strip().lstrip('#') for c in frame.columns]
    if {'time','dayofyr'}.issubset(frame):
        years = pd.to_numeric(frame.time, errors='raise').astype(int)
        days = pd.to_numeric(frame.dayofyr, errors='raise').astype(int)
        frame['date'] = pd.to_datetime(years.astype(str)+'-01-01') + pd.to_timedelta(days-1,unit='D')
        if not (frame.date.dt.year.to_numpy() == years.to_numpy()).all():
            raise ValueError('Invalid DayCent day-of-year')
        frame['year'] = years
    return frame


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
        for parameter in spec.parameters:
            if parameter['name'] in spec.theta:
                target = parameter['target']
                patch_parameter(inside(work, target['file']), target['field'],
                                spec.theta[parameter['name']], target.get('code'))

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
        if 'Execution success.' not in (work / 'execution.log').read_text(errors='replace'):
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
