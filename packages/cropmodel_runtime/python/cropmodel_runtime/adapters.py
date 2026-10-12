from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
import pandas as pd
from .core import inside


def _node(tree, path):
    nodes = [tree]
    bits = path.strip('/').split('/')
    if bits and bits[0] == tree.get('Name'):
        bits = bits[1:]
    for bit in bits:
        nodes = [c for n in nodes for c in n.get('Children', []) if c.get('Name') == bit]
    if len(nodes) != 1:
        raise ValueError(f'APSIM node path must match exactly once: {path} ({len(nodes)} matches)')
    return nodes[0]


def patch_apsim(tree, target, value):
    node = _node(tree, target['node'])
    if 'manager_key' in target:
        entries = [p for p in node.get('Parameters', []) if p['Key'] == target['manager_key']]
        if len(entries) != 1:
            raise ValueError(f'APSIM manager parameter must match exactly once: {target}')
        entries[0]['Value'] = str(value)
    else:
        steps = target['property'].strip('/').split('/')
        for step in steps[:-1]:
            node = node[int(step)] if isinstance(node, list) else node[step]
        key = int(steps[-1]) if isinstance(node, list) else steps[-1]
        if isinstance(node, dict) and key not in node:
            raise ValueError(f'APSIM property absent: {target}')
        node[key] = value


def _identity(value):
    if pd.isna(value):
        raise ValueError('Missing simulation, treatment, or cycle identity')
    if isinstance(value, (int, float)) and math.isfinite(value) and float(value).is_integer():
        return str(int(value))
    return str(value)


def _records(spec, tables):
    rows = []
    for mapping in spec.mappings:
        table = mapping['table']
        if table not in tables:
            raise ValueError(f'Required output table missing: {table}')
        df = tables[table]
        if mapping.get('aggregate'):
            aggregation = mapping['aggregate']
            method = aggregation['method']
            groups = aggregation['group_by']
            if method not in ('sum', 'mean', 'min', 'max', 'first', 'last') or not groups or set(groups) - set(df):
                raise ValueError('Invalid explicit report aggregation')
            if mapping.get('filter'):
                for key, value in mapping['filter'].items():
                    df = df[df[key].astype(str) == str(value)]
            if mapping['column'] not in df:
                raise ValueError('Missing aggregation column')
            df = df.copy()
            df[mapping['column']] = pd.to_numeric(df[mapping['column']], errors='coerce')
            if not df[mapping['column']].map(lambda x: pd.notna(x) and math.isfinite(float(x))).all():
                raise ValueError('Aggregation cannot hide missing report values')
            if aggregation.get('require_full_year'):
                if 'date' not in df or 'year' not in groups:
                    raise ValueError('Full-year aggregation requires dates and year groups')
                for _, group in df.groupby(groups):
                    dates = pd.to_datetime(group.date).sort_values()
                    expected = pd.date_range(f'{int(group.year.iloc[0])}-01-01', f'{int(group.year.iloc[0])}-12-31')
                    if list(dates) != list(expected):
                        raise ValueError('Incomplete calendar year in daily report')
            df = df.groupby(groups, as_index=False)[mapping['column']].agg(method)
        required = [mapping['column']]
        required += [mapping[k] for k in ('date_column', 'cycle_column', 'simulation_column', 'treatment_column') if k in mapping]
        missing = set(required) - set(df.columns)
        if missing:
            raise ValueError(f'Missing output columns in {table}: {sorted(missing)}')
        if df.empty:
            raise ValueError(f'Empty required output table: {table}')
        before = len(rows)
        for _, row in df.iterrows():
            if not mapping.get('aggregate') and mapping.get('filter') and any(str(row.get(k)) != str(v) for k, v in mapping['filter'].items()):
                continue
            value = pd.to_numeric(row[mapping['column']], errors='coerce')
            if mapping.get('value_type') == 'date':
                raw = row[mapping['column']]
                dt = pd.to_datetime(raw, errors='coerce')
                value = None if pd.isna(dt) else dt.date().isoformat()
            else:
                value = None if pd.isna(value) or not math.isfinite(float(value)) or (spec.model == 'dssat' and value == -99) else float(value) * mapping.get('scale', 1.0) + mapping.get('offset', 0.0)
            date = None
            if 'date_column' in mapping:
                dt = pd.to_datetime(row[mapping['date_column']], errors='coerce')
                if pd.isna(dt):
                    raise ValueError('Invalid output date')
                date = dt.date().isoformat()
            if mapping['kind'] == 'daily' and date is None:
                raise ValueError('Daily records require a date column')
            rows.append(dict(task_id=spec.task_id, model=spec.model,
                site_id=str(spec.metadata.get('site_id', spec.task_id)),
                scenario_id=str(spec.metadata.get('scenario_id', 'default')),
                simulation=_identity(row[mapping['simulation_column']]) if 'simulation_column' in mapping else '1',
                treatment=_identity(row[mapping['treatment_column']]) if 'treatment_column' in mapping else '1',
                cycle=_identity(row[mapping['cycle_column']]) if 'cycle_column' in mapping else '1',
                kind=mapping['kind'], date=date, variable=mapping['variable'], value=value,
                unit=mapping['unit']))
            for key in ('source_unit', 'carbon_fraction', 'soc_depth_cm', 'period_basis'):
                if mapping.get(key) is not None:
                    rows[-1][key] = mapping[key]
            if mapping.get('aggregate'):
                rows[-1]['aggregation'] = mapping['aggregate']['method']
        if len(rows) == before:
            raise ValueError(f'No rows matched required output mapping: {table}/{mapping["variable"]}')
    keys = [(r['task_id'], r['simulation'], r['treatment'], r['cycle'], r['kind'], r['date'], r['variable']) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError('Duplicate output identities; configure simulation, treatment and cycle columns')
    return rows


class DSSATAdapter:
    """Uses the preserved DSSAT writers and parsers without changing their APIs."""
    def prepare(self, spec, work):
        entry = inside(work, spec.entrypoint)
        if len(entry.stem) != 8:
            raise ValueError('DSSAT FileX basename must have exactly eight characters')
        # Never let a template output masquerade as a completed simulation.
        # Mapped reports may include supplements or custom output names. Keep
        # unrelated input CSVs, but never let a mapped CSV shadow a fresh OUT.
        output_stems = {'summary', 'plantgro', 'evaluate', 'soilwat', 'soilni', 'soilorg'}
        output_stems.update(str(m['table']).lower() for m in spec.mappings)
        for p in work.rglob('*'):
            if p.is_file() and (p.suffix.upper() == '.OUT' or
                               (p.suffix.lower() == '.csv' and p.stem.lower() in output_stems)):
                p.unlink()
        if spec.theta:
            from .genotype import edit_cultivar, edit_ecotype
            for parameter in spec.parameters:
                if parameter['name'] not in spec.theta:
                    continue
                target = parameter['target']
                path = inside(work, target['file'])
                value = spec.theta[parameter['name']]
                if target['kind'] == 'cultivar':
                    edit_cultivar(path, target['id'], {target['field']: value})
                elif target['kind'] == 'ecotype':
                    edit_ecotype(path, target['id'], {target['field']: value})
                else:
                    raise ValueError('Unsupported DSSAT parameter target; use cultivar or ecotype')
        from cropmodel_runtime import write_dssbatch, write_dssbatch_sequence
        treatments = spec.options.get('treatments', [1])
        if spec.options.get('continuous'):
            if len(treatments) != 1:
                raise ValueError('Use one continuous rotation treatment per task')
            write_dssbatch_sequence(str(entry), int(treatments[0]),
                                   int(spec.options.get('seq_start', 1)),
                                   int(spec.options.get('seq_end', 1)), str(work / 'DSSBatch.V48'))
        else:
            write_dssbatch(str(entry), treatments, str(work / 'DSSBatch.V48'))

    def command(self, spec, work):
        return spec.command + (['Q'] if spec.options.get('continuous') else ['B']) + ['DSSBatch.V48']

    def collect(self, spec, work):
        from cropmodel_runtime import read_run_directory
        err = work / 'ERROR.OUT'
        if err.exists() and err.stat().st_size:
            raise RuntimeError('DSSAT produced ERROR.OUT; inspect run directory')
        tables = read_run_directory(str(work))
        return _records(spec, tables)


class APSIMAdapter:
    """APSIM Next Generation JSON templates and SQLite reports only."""
    def prepare(self, spec, work):
        db = inside(work, spec.options.get('database', str(Path(spec.entrypoint).with_suffix('.db'))))
        for p in (db, Path(str(db) + '-wal'), Path(str(db) + '-shm')):
            if p.is_file():
                p.unlink()
        entry = inside(work, spec.entrypoint)
        if entry.suffix != '.apsimx':
            raise ValueError('APSIM adapter requires .apsimx; Classic XML is unsupported')
        tree = json.loads(entry.read_text(encoding='utf-8-sig'))
        for change in spec.options.get('overrides', []):
            patch_apsim(tree, change['target'], change['value'])
        for p in spec.parameters:
            if p['name'] in spec.theta:
                patch_apsim(tree, p['target'], spec.theta[p['name']])
        # Weather must be staged and checksummed, not resolved from an untracked installation.
        def verify(node):
            if 'Models.Climate.Weather,' in node.get('$type', '') and not node.get('FileName'):
                raise ValueError('APSIM weather requires a staged relative file')
            for key in ('FileName', 'Filename', 'ConstantsFile'):
                filename = node.get(key)
                if filename:
                    resolved = (entry.parent / filename).resolve()
                    if Path(filename).is_absolute() or '%root%' in filename or not resolved.is_relative_to(work.resolve()) or not resolved.is_file():
                        raise ValueError(f'APSIM input {key} must be a staged relative file: {filename}')
            for child in node.get('Children', []):
                verify(child)
        verify(tree)
        entry.write_text(json.dumps(tree, indent=2), encoding='utf-8')

    def command(self, spec, work):
        # One model worker per externally scheduled task prevents nested oversubscription.
        if any(arg.startswith('--cpu-count') for arg in spec.options.get('args', [])):
            raise ValueError('APSIM worker count is owned by the grid scheduler')
        return spec.command + [spec.entrypoint, '--cpu-count=1'] + list(spec.options.get('args', []))

    def collect(self, spec, work):
        db = inside(work, spec.options.get('database', str(Path(spec.entrypoint).with_suffix('.db'))))
        if not db.is_file():
            raise FileNotFoundError(f'APSIM did not produce {db.name}')
        tables = {}
        # APSIM has exited and the runtime still owns this isolated run's lock.
        # Some SQLite builds need write access to initialize WAL sidecars even
        # for SELECTs. mode=rw permits recovery but never creates a missing DB;
        # query_only prevents SQL writes while preserving committed WAL rows.
        with closing(sqlite3.connect(db.as_uri() + '?mode=rw', uri=True)) as con:
            con.execute('PRAGMA query_only=ON')
            existing = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError('APSIM database integrity check failed')
            if '_Messages' in existing:
                errors = con.execute('SELECT Message FROM "_Messages" WHERE MessageType = 0').fetchall()
                if errors:
                    raise ValueError('APSIM reported simulation errors: ' + '; '.join(str(r[0]) for r in errors[:3]))
            for name in {m['table'] for m in spec.mappings}:
                if name not in existing:
                    raise ValueError(f'Missing APSIM report: {name}')
                quoted = '"' + name.replace('"', '""') + '"'
                tables[name] = pd.read_sql_query('SELECT * FROM ' + quoted, con)
        for check in spec.options.get('output_checks', []):
            table = check['table']
            if table not in tables:
                raise ValueError(f'Output check references unmapped table: {table}')
            frame = tables[table]
            simcol = check.get('simulation_column', 'SimulationID')
            if simcol not in frame:
                raise ValueError(f'Missing simulation identity column: {table}/{simcol}')
            groups = {_identity(k): g for k, g in frame.groupby(simcol, dropna=False)}
            if 'simulations' in check and set(groups) != {_identity(x) for x in check['simulations']}:
                raise ValueError(f'Incomplete simulations in report: {table}')
            for group in groups.values():
                if 'rows' in check and len(group) != check['rows']:
                    raise ValueError(f'Incomplete report row count: {table}')
                if 'start' in check:
                    actual = pd.to_datetime(group[check['date_column']], errors='coerce').sort_values().reset_index(drop=True)
                    expected = pd.Series(pd.date_range(check['start'], check['end']))
                    if not actual.equals(expected):
                        raise ValueError(f'Incomplete report date coverage: {table}')
                for column in check.get('finite_columns', []):
                    values = pd.to_numeric(group[column], errors='coerce')
                    if not values.map(lambda x: pd.notna(x) and math.isfinite(x)).all():
                        raise ValueError(f'Missing/nonfinite report values: {table}/{column}')
        return _records(spec, tables)
